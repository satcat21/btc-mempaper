"""Starting, stopping and watching the meme download.
"""
from flask import jsonify
from managers.auth_manager import require_auth
from utils.apt_run import clean_line
from utils.paths import PROJECT_ROOT
from utils.session_emit import emit_to_sessions
import os
import subprocess
import threading

# The weekly cron entry runs exactly this command; these routes give it a
# button so a new device does not have to wait until the scheduled day to
# get its memes, and so a failed scheduled run can be retried without SSH.
# State lives in the output directory rather than in this process — the
# downloader keeps its own status/stop files so a run survives a service
# restart, and the status route reads what it wrote.


def register(self):
    """Register the meme sync routes."""
    from mempaper_app import _safe_error

    def _meme_download_cmd(project_dir: str, extra_args: list | None = None) -> list:
        """Build the subprocess command for tools/sync_memes.py.

        Automatically appends --tor when tor_meme_downloads is enabled in config.
        extra_args (e.g. ['--update'] or ['--status']) are appended after the tor flag.
        """
        venv_python = os.path.join(project_dir, '.venv', 'bin', 'python')
        python = venv_python if os.path.exists(venv_python) else 'python3'
        script = os.path.join(project_dir, 'tools', 'sync_memes.py')
        cmd = [python, script]
        if self.config_manager.get('tor_meme_downloads', False):
            cmd.append('--tor')
        if extra_args:
            cmd.extend(extra_args)
        return cmd

    @self.app.route('/api/memes/sync-status', methods=['GET'])
    @require_auth(self.auth_manager)
    def meme_sync_status():
        """idle / running / paused / done, straight from the downloader."""
        try:
            out = subprocess.run(
                _meme_download_cmd(PROJECT_ROOT, ['--status']),
                cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30
            )
            status = (out.stdout or '').strip().splitlines()
            return jsonify({'success': True, 'status': status[-1] if status else 'idle'})
        except Exception as e:
            return jsonify({'success': False, 'message': _safe_error(e)}), 500

    @self.app.route('/api/memes/sync-stop', methods=['POST'])
    @require_auth(self.auth_manager)
    def meme_sync_stop():
        """Ask a running download to stop at the next clean point.

        The downloader is resumable, so this pauses rather than cancels: the
        discovered-UUID cache survives and the next run picks up where this one
        left off instead of re-walking several thousand tags.
        """
        try:
            subprocess.run(
                _meme_download_cmd(PROJECT_ROOT, ['--stop']),
                cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30
            )
            return jsonify({'success': True})
        except Exception as e:
            return jsonify({'success': False, 'message': _safe_error(e)}), 500

    @self.app.route('/api/memes/sync', methods=['POST'])
    @require_auth(self.auth_manager)
    def meme_sync_start():
        """Fetch memes that are not already on disk, streaming progress."""
        if getattr(self, '_meme_sync_running', False):
            return jsonify({'success': False, 'message': 'A meme sync is already running'}), 409

        # --update is the cheap path: it asks which UUIDs are new relative to
        # what is on disk instead of re-discovering the whole catalogue. A full
        # rescan is available from the CLI and deliberately not from a button —
        # it walks thousands of tags and takes hours on a Pi Zero.
        cmd = _meme_download_cmd(PROJECT_ROOT, ['--update'])

        def _run():
            self._meme_sync_running = True
            try:
                emit_to_sessions(self, 'meme_sync_output', {'line': self.translations.get('syncing_memes', 'Checking einundzwanzig-memes.space for new memes...'), 'header': True})
                proc = subprocess.Popen(
                    cmd, cwd=PROJECT_ROOT, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, bufsize=1
                )
                for line in proc.stdout:
                    emit_to_sessions(self, 'meme_sync_output', {'line': clean_line(line)})
                proc.wait()
                emit_to_sessions(self, 'meme_sync_done', {
                    'success': proc.returncode == 0,
                    'error': None if proc.returncode == 0 else f'Meme sync exited {proc.returncode}',
                })
            except Exception as e:
                print(f"Meme sync error: {e}")
                emit_to_sessions(self, 'meme_sync_done', {'success': False, 'error': _safe_error(e)})
            finally:
                self._meme_sync_running = False

        threading.Thread(target=_run, daemon=True).start()
        return jsonify({'success': True, 'message': 'Meme sync started'})
