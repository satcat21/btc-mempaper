"""Progress and control of the background wheel rebuild.
"""
from flask import jsonify
from managers.auth_manager import require_auth
from utils.paths import PROJECT_ROOT
from utils.wheel_platform import REBUILD_FLAG
import json
import os
import subprocess


def register(self):
    """Register the wheel rebuild routes."""
    from mempaper_app import _safe_error

    @self.app.route('/api/wheels/rebuild-status', methods=['GET'])
    @require_auth(self.auth_manager)
    def wheel_rebuild_status():
        """Where a background wheel rebuild has got to.

        The rebuild outlives the page that triggered it - it starts after the
        restart that ends an update and then runs for hours - so a page opened
        or reloaded meanwhile has no events to replay. This is what it reads
        instead.
        """
        # The build unit is a separate process, so its progress arrives as a
        # file rather than as events. It is read first: when both exist the unit
        # is the one doing the work, and the in-process state is left over from
        # a device that had no unit at the time.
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
                try:
                    probe = subprocess.run(
                        ['systemctl', 'is-active', 'mempaper-build.service'],
                        capture_output=True, text=True, timeout=10)
                    status['running'] = probe.stdout.strip() == 'active'
                except Exception:
                    pass
            status['source'] = 'unit'
            return jsonify({'success': True, **status})
        except (OSError, ValueError):
            pass

        state = getattr(self, '_wheel_rebuild_state', None)
        if not state:
            return jsonify({'success': True, 'running': False, 'log': []})
        return jsonify({'success': True, 'source': 'app', **state})

    @self.app.route('/api/wheels/rebuild-now', methods=['POST'])
    @require_auth(self.auth_manager)
    def wheel_rebuild_now():
        """Start the rebuild the device has been holding.

        Boot records what needs doing and stops there, because on this hardware
        the work runs for hours and pinning a version whose published wheel
        already suits the CPU is usually the better answer. This is the other
        choice, taken deliberately.
        """
        try:
            self._start_wheel_rebuild_if_needed(start=True)
            return jsonify({'success': True})
        except Exception as exc:
            return jsonify({'success': False, 'error': _safe_error(exc, 'Could not start')}), 500

    @self.app.route('/api/wheels/stop', methods=['POST'])
    @require_auth(self.auth_manager)
    def wheel_rebuild_stop():
        """Stop a running build and keep what it has already finished.

        Without this the only way out of a rebuild measured in hours is to know
        the queue file's name and have an SSH session, which is not a state to
        leave anyone in.
        """
        try:
            subprocess.run(['sudo', '-n', 'systemctl', 'stop',
                            'mempaper-build.service'],
                           capture_output=True, timeout=30)
        except Exception:
            pass
        # The queue is what would restart it on the next boot, so stopping the
        # unit without clearing it only defers the same run.
        for name in ('cache/build-queue.json', REBUILD_FLAG):
            try:
                os.remove(os.path.join(PROJECT_ROOT, name))
            except OSError:
                pass
        return jsonify({'success': True})
