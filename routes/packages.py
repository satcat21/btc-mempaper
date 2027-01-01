"""System packages: dependency status, system update and full upgrade.
"""
from flask import jsonify
from managers.auth_manager import require_auth
from services.system_upgrade import FullUpgrade, SystemUpdate, upgrade_preview
from utils.session_emit import emit_to_sessions
import threading


def register(self):
    """Register the system package routes."""
    from mempaper_app import _safe_error

    def _busy():
        return getattr(self, '_apt_running', False) or getattr(self, '_update_running', False)

    @self.app.route('/api/system/dependency-status', methods=['GET'])
    @require_auth(self.auth_manager)
    def get_dependency_status():
        """Return any apt-dependency compatibility issues found at startup
        (e.g. nft/dnsmasq syntax breaking after a system package update)."""
        issues = self._dependency_health_issues
        return jsonify({'success': True, 'issues': issues or []})

    @self.app.route('/api/system/update-packages', methods=['POST'])
    @require_auth(self.auth_manager)
    def update_system_packages():
        """Run apt update && apt upgrade -y in background, streaming output via SocketIO."""
        if getattr(self, '_apt_running', False):
            return jsonify({'success': False, 'message': 'System update already in progress'}), 409
        threading.Thread(target=SystemUpdate(self).run, daemon=True).start()
        return jsonify({'success': True, 'message': 'System update started'})

    @self.app.route('/api/system/upgrade-preview', methods=['POST'])
    @require_auth(self.auth_manager)
    def start_upgrade_preview():
        """Start the preview in the background; the result arrives over the socket.

        `apt-get -s dist-upgrade` reads every package list, and on a Pi Zero
        with a cold page cache that outlasts what a browser, proxy or tunnel
        will wait for one HTTP response. So this returns at once and emits
        `upgrade_preview_done` when apt is done. A second click while one is
        running joins it rather than starting another simulation.
        """
        if _busy():
            return jsonify({'success': False, 'message': 'An update is already in progress'}), 409
        if getattr(self, '_preview_running', False):
            return jsonify({'success': True, 'message': 'Preview already running'})

        def _run():
            self._preview_running = True
            try:
                payload = upgrade_preview()
            except Exception as exc:
                payload = {'success': False,
                           'message': _safe_error(exc, 'Could not simulate the full upgrade')}
            finally:
                self._preview_running = False
            emit_to_sessions(self, 'upgrade_preview_done', payload)

        threading.Thread(target=_run, daemon=True).start()
        return jsonify({'success': True, 'message': 'Preview started'})

    @self.app.route('/api/system/full-upgrade', methods=['POST'])
    @require_auth(self.auth_manager)
    def full_upgrade_system():
        """Run the full upgrade in background, streaming output via SocketIO."""
        if _busy():
            return jsonify({'success': False, 'message': 'An update is already in progress'}), 409
        threading.Thread(target=FullUpgrade(self).run, daemon=True).start()
        return jsonify({'success': True, 'message': 'Full upgrade started'})
