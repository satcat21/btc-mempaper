"""Version reporting, the release list and software updates.
"""
from flask import jsonify
from flask import request
from managers.auth_manager import require_auth
from services.releases import available_releases
from services.software_update import SoftwareUpdate, current_commit, current_tag, fetch_tag
import threading


def register(self):
    """Register the updates routes."""
    from mempaper_app import _safe_error

    @self.app.route('/api/update/current', methods=['GET'])
    @require_auth(self.auth_manager)
    def get_current_version():
        """Get the currently checked-out git tag/commit."""
        try:
            return jsonify({
                'success': True,
                'current_tag': current_tag(),
                'current_commit': current_commit(short=True)
            })
        except Exception as e:
            print(f"Error getting current version: {e}")
            return jsonify({'success': False, 'message': _safe_error(e)}), 500

    @self.app.route('/api/update/releases', methods=['GET'])
    @require_auth(self.auth_manager)
    def get_available_releases():
        """List the releases that can be installed from the git remote."""
        try:
            return jsonify({'success': True, **available_releases()})
        except Exception as e:
            return jsonify({
                'success': False,
                'message': _safe_error(e, 'Failed to fetch releases')
            }), 502

    @self.app.route('/api/update/install', methods=['POST'])
    @require_auth(self.auth_manager)
    def install_update():
        """Install a specific release by checking out its git tag."""
        if getattr(self, '_update_running', False):
            return jsonify({'success': False, 'message': 'Update already in progress'}), 409

        data = request.json or {}
        tag = data.get('tag', '').strip()
        if not tag:
            return jsonify({'success': False, 'message': 'No tag specified'}), 400
        if not fetch_tag(tag):
            return jsonify({'success': False, 'message': f'Tag {tag} not found'}), 404

        threading.Thread(target=SoftwareUpdate(self, tag).run, daemon=True).start()
        return jsonify({'success': True, 'message': 'Update started'})
