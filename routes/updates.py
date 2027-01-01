"""Version reporting, the release list and software updates.
"""
from flask import jsonify
from flask import request
from services.installed_version import installed_version
from services.releases import available_releases
from services.software_update import SoftwareUpdate, fetch_tag
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
import threading

routes = RouteGroup()
register = routes.register


@routes.route('/api/update/current', methods=['GET'])
@signed_in
def get_current_version(self):
    """Get the currently checked-out git tag/commit."""
    try:
        version = installed_version()
        return jsonify({
            'success': True,
            'current_tag': version['tag'],
            'current_commit': version['commit']
        })
    except Exception as e:
        print(f"Error getting current version: {e}")
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/update/releases', methods=['GET'])
@signed_in
def get_available_releases(self):
    """List the releases that can be installed from the git remote.

    Answers with the list from the last check where there is one. With
    ?refresh=1 the remote is asked.
    """
    try:
        return jsonify({'success': True, **available_releases(
            refresh=request.args.get('refresh') == '1')})
    except Exception as e:
        return jsonify({
            'success': False,
            'message': safe_error(e, 'Failed to fetch releases')
        }), 502


@routes.route('/api/update/install', methods=['POST'])
@signed_in
def install_update(self):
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
