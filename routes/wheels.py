"""Progress and control of the background wheel rebuild.
"""
from flask import jsonify
from services.rebuild_queue import BUILD_UNIT, pending_rebuilds, unit_active
from utils.paths import PROJECT_ROOT
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
import json
import os
import subprocess

routes = RouteGroup()
register = routes.register


def _rebuild_progress(self):
    """Where the current or last rebuild has got to."""
    state = getattr(self, '_wheel_rebuild_state', None) or {}
    if state.get('running'):
        return {'source': 'app', **state}

    # The build unit is a separate process, so its progress arrives as a
    # file rather than as events.
    status_path = os.path.join(PROJECT_ROOT, 'cache', 'build-status.json')
    try:
        with open(status_path) as fh:
            status = json.load(fh)
        # The worker writes 'running' as it goes and clears it when it
        # finishes - but a run killed by a service restart never reaches
        # that line, so the file claims a build is in progress for ever
        # after. systemd knows the truth, and the grant to ask it exists
        # for exactly this.
        if status.get('running'):
            status['running'] = unit_active() is not False
        status['source'] = 'unit'
        return status
    except (OSError, ValueError):
        pass

    return {'source': 'app', 'running': False, 'log': [], **state}


@routes.route('/api/wheels/rebuild-status', methods=['GET'])
@signed_in
def wheel_rebuild_status(self):
    """Progress of the background wheel rebuild, and what waits for one.

    The rebuild outlives the page that triggered it - it runs for hours - so a
    page opened or reloaded meanwhile has no events to replay. This is what it
    reads instead.
    """
    return jsonify({'success': True, **_rebuild_progress(self),
                    'pending': [f'{n}=={v}' for n, v, _ in pending_rebuilds()]})


@routes.route('/api/wheels/rebuild-now', methods=['POST'])
@signed_in
def wheel_rebuild_now(self):
    """Start the rebuild the device has been holding.

    Boot records what needs doing and stops there, because on this hardware
    the work runs for hours and pinning a version whose published wheel
    already suits the CPU is usually the better answer. This is the other
    choice, taken deliberately.
    """
    # Two pip runs at once would corrupt the virtualenv they share.
    if getattr(self, '_update_running', False) or _rebuild_progress(self).get('running'):
        return jsonify({'success': False, 'message': 'An update is already in progress'}), 409
    if not pending_rebuilds():
        return jsonify({'success': False, 'message': 'No package is waiting for a rebuild'}), 409
    try:
        self._start_wheel_rebuild_if_needed(start=True)
        return jsonify({'success': True})
    except Exception as exc:
        return jsonify({'success': False, 'message': safe_error(exc, 'Could not start')}), 500


@routes.route('/api/wheels/stop', methods=['POST'])
@signed_in
def wheel_rebuild_stop(self):
    """Stop a running build. What it has not finished waits to be started again.

    Without this the only way out of a rebuild measured in hours is to know
    the unit's name and have an SSH session, which is not a state to leave
    anyone in.
    """
    rebuild = getattr(self, '_wheel_rebuild', None)
    if rebuild is not None:
        rebuild.stop()
    # Longer than the unit's own TimeoutStopSec, after which systemd kills it.
    try:
        subprocess.run(['sudo', '-n', 'systemctl', 'stop', BUILD_UNIT],
                       capture_output=True, timeout=45)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"Could not stop the build unit: {exc}")
    if unit_active():
        return jsonify({'success': False, 'message': 'The rebuild is still running'}), 500
    return jsonify({'success': True})
