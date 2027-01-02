"""System packages: dependency status, system update and full upgrade.
"""
from flask import jsonify, request
from services.system_upgrade import FullUpgrade, preview_is_ready, upgrade_preview
from utils.session_emit import emit_to_sessions
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
import threading

routes = RouteGroup()
register = routes.register


def _busy(self):
    return self._apt_running or self._update_running


@routes.route('/api/system/dependency-status', methods=['GET'])
@signed_in
def get_dependency_status(self):
    """Return any apt-dependency compatibility issues found at startup
    (e.g. nft/dnsmasq syntax breaking after a system package update)."""
    issues = self._dependency_health_issues
    return jsonify({'success': True, 'issues': issues or []})


@routes.route('/api/system/upgrade-preview', methods=['POST'])
@signed_in
def start_upgrade_preview(self):
    """Start the preview in the background; the result arrives over the socket.

    `apt-get -s dist-upgrade` reads every package list, and on a Pi Zero
    with a cold page cache that outlasts what a browser, proxy or tunnel
    will wait for one HTTP response. So this returns at once and emits
    `upgrade_preview_done` when apt is done. A second click while one is
    running joins it rather than starting another simulation.

    The settings page calls this with ?prepare=1 when it opens, so that the
    answer is usually there before anyone asks.
    """
    prepare = request.args.get('prepare') == '1'
    if _busy(self):
        return jsonify({'success': False, 'message': 'An update is already in progress'}), 409
    if self._preview_running:
        return jsonify({'success': True, 'message': 'Preview already running'})
    if prepare and preview_is_ready():
        return jsonify({'success': True, 'message': 'Preview is ready'})
    self._preview_running = True

    def _run():
        try:
            payload = upgrade_preview(low_priority=prepare)
        except Exception as exc:
            payload = {'success': False,
                       'message': safe_error(exc, 'Could not simulate the full upgrade')}
        finally:
            self._preview_running = False
        emit_to_sessions(self, 'upgrade_preview_done', payload)

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({'success': True, 'message': 'Preview started'})


@routes.route('/api/system/full-upgrade', methods=['POST'])
@signed_in
def full_upgrade_system(self):
    """Run the full upgrade in background, streaming output via SocketIO."""
    if _busy(self):
        return jsonify({'success': False, 'message': 'An update is already in progress'}), 409
    threading.Thread(target=FullUpgrade(self).run, daemon=True).start()
    return jsonify({'success': True, 'message': 'Full upgrade started'})
