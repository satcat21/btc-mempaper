"""Installing a mempaper release from its git tag.

SoftwareUpdate runs the steps in order and reports each one to the settings
page. A step that cannot go on without leaving a broken install calls _abort(),
which checks the previous commit out again and ends the update.
"""
from services.installed_version import current_commit, current_tag
from utils.apt_requirements import package_names, parse_apt_requirements, pinned_versions
from utils.apt_run import (APT_WRITABLE_MOUNTS, clean_line, line_emitter, permissions_hint,
                           refresh_root_helpers, run_apt_step, run_postinstall)
from utils.errors import safe_error
from utils.mounts import swap_for_build
from utils.paths import PROJECT_ROOT
from utils.service_control import restart_service
from utils.session_emit import emit_to_sessions
from services.rebuild_queue import save_pending
from utils.wheel_platform import build_env, incompatible_dists
import os
import re
import subprocess
import sys

# Everything an update uses is imported above, so it is loaded before the
# checkout: an import after it would read the new release's file into a process
# still running the old one.

APT_INSTALL_WRAPPER = '/usr/local/bin/mempaper-apt-install'
POSTINSTALL_WRAPPER = '/usr/local/bin/mempaper-postinstall'
PYTHON_UPGRADE_WRAPPER = '/usr/local/bin/mempaper-upgrade-python'


class _UpdateAborted(Exception):
    """The update was rolled back; the message is for the user."""


def _git(*args):
    subprocess.check_call(['git', *args], cwd=PROJECT_ROOT,
                          stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)


def fetch_tag(tag):
    """Fetch the remote's tags; True when `tag` is among those known here."""
    try:
        _git('fetch', '--tags', '--force')
        _git('rev-parse', f'refs/tags/{tag}')
    except subprocess.CalledProcessError:
        return False
    return True


def _declared_packages(ref, path):
    """The lines a requirements file declares in `ref`, or None if it is absent."""
    out = subprocess.run(['git', 'show', f'{ref}:{path}'],
                         cwd=PROJECT_ROOT, capture_output=True, text=True)
    if out.returncode != 0:
        return None
    return [ln.strip() for ln in out.stdout.splitlines()
            if ln.strip() and not ln.strip().startswith('#')]


def _pillow_pin(declared):
    for entry in declared or []:
        if m := re.match(r'pillow\s*==\s*([^\s#;]+)', entry, re.IGNORECASE):
            return m.group(1)
    return None


def changed_dependencies(tag):
    """(python, apt, pillow): which declared packages differ between HEAD and `tag`.

    Compares the parsed lists rather than the raw files, so that editing a
    comment does not cost a full apt or pip run, which takes minutes on a Pi
    Zero. The same goes for Pillow, whose pinned version decides: a change there
    means a rebuild from source. A file that cannot be read on either side
    counts as changed, so an unreadable ref installs rather than silently skips.
    """
    try:
        target = f'refs/tags/{tag}'
        before = _declared_packages('HEAD', 'requirements.txt')
        after = _declared_packages(target, 'requirements.txt')
        apt_before = _declared_packages('HEAD', 'apt-requirements.txt')
        apt_after = _declared_packages(target, 'apt-requirements.txt')
    except Exception:
        return True, True, False
    python_changed = before is None or after is None or before != after
    apt_changed = apt_before is None or apt_after is None or apt_before != apt_after
    return python_changed, apt_changed, _pillow_pin(before) != _pillow_pin(after)


def required_python_minor():
    """The Python 3 minor this checkout needs on this OS release, or None.

    tools/python_version maps an OS codename to a minor. A missing or malformed
    file states no requirement.
    """
    path = os.path.join(PROJECT_ROOT, 'tools', 'python_version')
    if not os.path.exists(path):
        return None
    codename = ''
    try:
        with open('/etc/os-release') as f:
            for line in f:
                if line.startswith('VERSION_CODENAME='):
                    codename = line.split('=', 1)[1].strip().strip('"').lower()
                    break
    except OSError:
        pass
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if '=' in line and not line.startswith('#'):
                    name, minor = line.split('=', 1)
                    if name.strip().lower() == codename:
                        return int(minor.strip())
    except (ValueError, OSError):
        pass
    return None


class SoftwareUpdate:
    """One installation of a release, reported over the socket as it goes."""

    def __init__(self, app, tag):
        self.app = app
        self.tag = tag
        self.rollback_commit = None

    # ── Reporting ─────────────────────────────────────────────────────────

    def _emit(self, event, data):
        emit_to_sessions(self.app, event, data)

    def _emitter(self, phase):
        """The say(line, header=False) callback the apt helpers take."""
        return line_emitter(self._emit, 'update_output', phase,
                            self.app.config.get('language', 'en'))

    def _say(self, phase, line, header=True):
        self._emitter(phase)(line, header=header)

    def _text(self, key, default, **values):
        return self.app.translations.get(key, default).format(**values)

    def _stream(self, phase, cmd, **kwargs):
        """Run a command, showing its output; returns the exit code."""
        proc = subprocess.Popen(cmd, cwd=PROJECT_ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1, **kwargs)
        for line in proc.stdout:
            self._say(phase, clean_line(line), header=False)
        proc.wait()
        return proc.returncode

    def _abort(self, message):
        """Go back to the previous commit and end the update with `message`."""
        _git('checkout', self.rollback_commit)
        raise _UpdateAborted(message)

    # ── The update ────────────────────────────────────────────────────────

    def run(self):
        """Install the release and restart, or report why not."""
        self.app._update_running = True
        try:
            self._install()
        except _UpdateAborted as aborted:
            self._emit('update_done', {'success': False, 'error': str(aborted)})
        except Exception as e:
            self._emit('update_done', {'success': False, 'error': safe_error(e, 'Update error')})
        finally:
            self.app._update_running = False

    def _install(self):
        self.rollback_commit = current_commit()
        rollback_tag = current_tag()
        python_changed, apt_changed, pillow_changed = changed_dependencies(self.tag)

        self._checkout()
        # Before anything below that runs as root: the Python upgrade, the apt
        # reconcile and the post-install step all read root's copies of this
        # release's files.
        refresh_root_helpers(PROJECT_ROOT, self.app.translations, self._emitter('apt'))
        self._upgrade_python()
        self._install_apt_packages(apt_changed)
        self._apply_postinstall()
        self._install_python_packages(python_changed)
        self._flag_foreign_wheels()
        if pillow_changed:
            self._flag_pillow()
        self._minify()

        # Emitted before update_done, on which the page stops listening for output.
        self._say('restart', self._text('restarting_service', 'Restarting mempaper service...'))
        self._emit('update_done', {
            'success': True,
            'tag': self.tag,
            'rollback_tag': rollback_tag,
            'rollback_commit': self.rollback_commit
        })
        self._wait_for_display()
        restart_service()

    def _checkout(self):
        self._say('git', self._text('checking_out_code', 'Switching to {tag}...', tag=self.tag))
        _git('reset', '--hard')
        _git('checkout', f'refs/tags/{self.tag}')
        self._say('git', self._text('checked_out', 'The files of {tag} are in place', tag=self.tag))

    def _upgrade_python(self):
        """Move to the Python minor this release needs, if it needs a newer one.

        The venv is bound to the installed minor, so with a mismatch pip fails
        or installs incompatible wheels.
        """
        required = required_python_minor()
        if required is None or sys.version_info.minor >= required:
            return
        self._say('pip', self._text(
            'python_upgrade_start', 'This release needs Python 3.{required}, installed is 3.{current}. '
            'Python is upgraded first...', required=required, current=sys.version_info.minor))
        self._say('pip', self._text(
            'python_upgrade_time', 'All Python packages are installed again, '
            'which takes 20 to 30 minutes on a Pi Zero.'), header=False)
        try:
            code = self._stream('pip', ['sudo', PYTHON_UPGRADE_WRAPPER])
        except Exception as e:
            self._say('pip', f'Warning: {e}', header=False)
            code = None
        if code != 0:
            self._abort(self._text(
                'python_upgrade_failed', 'Python could not be upgraded to 3.{required}. Try it over SSH: '
                'cd {path} && sudo bash tools/upgrade_python.sh', required=required, path=PROJECT_ROOT))
        self._say('pip', self._text(
            'python_upgrade_done', 'Python 3.{required} is installed, the mempaper update continues',
            required=required))

    def _install_apt_packages(self, declaration_changed):
        """Bring the installed packages in line with apt-requirements.txt.

        Compares against dpkg as well as between the two releases. A declared
        package that never landed, or a pinned one at another version, would
        otherwise stay that way through every update that leaves the file alone.
        """
        entries = parse_apt_requirements(os.path.join(PROJECT_ROOT, 'apt-requirements.txt'))
        names = package_names(entries)
        if not names:
            return

        missing = self.app._missing_apt_packages(names)
        if missing:
            self._say('apt', self._text('packages_missing', 'Not installed yet: {names}',
                                        names=', '.join(missing)))
        drifted = self.app._drifted_pins(pinned_versions(entries))
        if drifted:
            self._say('apt', self._text('packages_other_version', 'Not at the required version: {names}',
                                        names=', '.join(drifted)))
        if not (declaration_changed or missing or drifted):
            self._say('apt', self._text('system_deps_unchanged',
                                        'All system packages mempaper needs are already installed'))
            return

        self._say('apt', self._text('installing_system_deps',
                                    'Installing the system packages mempaper needs...'))
        try:
            # They may be read-only after an unclean shutdown, and a hook that
            # cannot write fails dpkg's configure step and every later apt run.
            for target in APT_WRITABLE_MOUNTS:
                subprocess.run(['sudo', 'mount', '-o', 'remount,rw', target],
                               timeout=10, capture_output=True)
            if not os.path.exists(APT_INSTALL_WRAPPER):
                self._say('apt', permissions_hint(self.app.translations, PROJECT_ROOT))
                return
            run_apt_step('reconcile', self._emitter('apt'))
            # Ask dpkg rather than trust the exit code: the user needs to know
            # which package is missing, not that something failed.
            missing = self.app._missing_apt_packages(names)
            drifted = self.app._drifted_pins(pinned_versions(entries))
            if missing:
                self._say('apt', self._text('packages_still_missing', 'Warning: could not be installed: {names}',
                                            names=', '.join(missing)))
            if drifted:
                self._say('apt', self._text('packages_still_other_version',
                                            'Warning: still not at the required version: {names}',
                                            names=', '.join(drifted)))
            if not missing and not drifted:
                self._say('apt', self._text('system_deps_installed',
                                            'All system packages mempaper needs are installed'))
        except Exception as e:
            self._say('apt', f'Warning: {e}', header=False)

    def _apply_postinstall(self):
        """Re-apply the system configuration in tools/postinstall.sh.

        Run on every update, so that a step a release adds reaches devices that
        are updated as well as new ones. The script is idempotent.
        """
        if os.path.exists(POSTINSTALL_WRAPPER):
            run_postinstall(POSTINSTALL_WRAPPER, self.app.translations, self._emitter('apt'))
            return
        # Creating the wrapper needs root, so name the command that does it.
        self._say('apt', permissions_hint(self.app.translations, PROJECT_ROOT))

    def _install_python_packages(self, declaration_changed):
        if not declaration_changed:
            self._say('pip', self._text('python_deps_unchanged',
                                        'This release needs no new Python packages'))
            return
        venv_pip = os.path.join(PROJECT_ROOT, '.venv', 'bin', 'pip')
        requirements = os.path.join(PROJECT_ROOT, 'requirements.txt')
        if not (os.path.exists(venv_pip) and os.path.exists(requirements)):
            return
        self._say('pip', self._text('installing_python_deps', 'Installing Python packages...'))
        # Scratch space on disk: a version with no wheel for this platform is
        # built from source, and /tmp is a tmpfs sized from RAM.
        with swap_for_build():
            code = self._stream('pip', [venv_pip, 'install', '-r', requirements], env=build_env())
        if code != 0:
            self._say('pip', self._text('pip_install_failed_rollback',
                                        'The Python packages could not be installed, '
                                        'going back to the previous version...'))
            self._abort(self._text('dep_install_failed_rollback',
                                   'The Python packages could not be installed. '
                                   'mempaper stays on the previous version.'))
        self._say('pip', self._text('python_deps_installed', 'Python packages installed'))

    def _flag_foreign_wheels(self):
        """Record extension modules this CPU cannot run.

        pip can replace a build install.sh made deliberately, which only shows
        in the compiled code. Rebuilding takes tens of minutes per package, so
        it waits to be started from the config page.
        """
        try:
            foreign = incompatible_dists()
            save_pending([(n, v, 0) for n, v, _ in foreign])
            if foreign:
                self._say('pip', self._text(
                    'wheel_rebuild_scheduled', 'Built for a newer processor than this device has, '
                    'can be rebuilt on the settings page: {names}',
                    names=', '.join(n for n, _, _ in foreign)))
        except Exception as e:
            self._say('pip', f'Wheel platform check skipped: {e}', header=False)

    def _flag_pillow(self):
        try:
            with open(os.path.join(PROJECT_ROOT, '.pillow-rebuild-needed'), 'w') as f:
                f.write('1')
            self._say('pip', self._text('pillow_rebuild_scheduled',
                                        'Pillow will be rebuilt from source after restart'))
        except Exception:
            pass

    def _minify(self):
        """Refresh the minified JS and CSS on devices that use them."""
        script = os.path.join(PROJECT_ROOT, 'tools', 'minify.py')
        dists = [os.path.join(PROJECT_ROOT, 'static', kind, 'dist') for kind in ('js', 'css')]
        if not os.path.exists(script) or not any(os.path.isdir(d) and os.listdir(d) for d in dists):
            return
        self._say('pip', self._text('reminifying_js_css',
                                    'Shrinking JavaScript and CSS for faster loading...'))
        try:
            if self._stream('pip', [sys.executable, script]) == 0:
                self._say('pip', self._text('js_css_minified_success', 'JavaScript and CSS are ready'))
            else:
                self._say('pip', self._text('minification_failed', 'Warning: JavaScript and CSS could not '
                                            'be shrunk, so pages load a little slower'))
        except Exception as e:
            self._say('pip', f'Warning: {e}', header=False)

    def _wait_for_display(self):
        """Let an e-ink refresh in progress finish before the restart."""
        if self.app._display_worker_lock.acquire(timeout=150):
            self.app._display_worker_lock.release()
            print("✅ Display idle — safe to restart")
        else:
            print("⚠️ Display lock timeout after 150s — restarting anyway")
