"""Scheduled software updates and the deferred Pillow rebuild.
"""
from services.software_update import changed_dependencies
from utils.apt_run import (PILLOW_NATIVE_DEPS, flag_pillow_rebuild, installed_versions,
                           refresh_root_helpers, remount_for_apt, restore_mounts, run_apt_step)
from utils.paths import PROJECT_ROOT
from utils.reboot_window import in_reboot_window, read_reboot_time
from utils.service_control import restart_now

import contextlib
import datetime
import os
import subprocess
import threading
import time

VENV_PIP = os.path.join(PROJECT_ROOT, '.venv', 'bin', 'pip')
PILLOW_FLAG = os.path.join(PROJECT_ROOT, '.pillow-rebuild-needed')

_WEEKDAYS = {'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6}


class UpdateSchedulerMixin:
    """Scheduled software updates and the deferred Pillow rebuild."""

    def _start_pillow_rebuild_if_needed(self):
        """Rebuild Pillow from source in the background if a previous update changed its version."""
        if not os.path.exists(PILLOW_FLAG) or not os.path.exists(VENV_PIP):
            return

        from utils.wheel_platform import SOURCE_BUILD_TIMEOUT

        def _rebuild():
            try:
                print("📦 Rebuilding Pillow from source for native WebP support (this may take ~15 min on Pi Zero)...")
                from utils.mounts import swap_for_build
                with swap_for_build():
                    subprocess.check_call(
                        [VENV_PIP, 'install', '--force-reinstall', '--no-cache-dir', '--no-binary', ':all:', 'Pillow'],
                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        timeout=SOURCE_BUILD_TIMEOUT
                    )
                os.remove(PILLOW_FLAG)
                print("✅ Pillow rebuilt from source. Restarting service to activate...")
                restart_now()
            except subprocess.TimeoutExpired:
                print("⚠️ Pillow source build timed out. Will retry on next restart.")
            except Exception as e:
                print(f"⚠️ Pillow source rebuild failed: {e}. ImageMagick fallback remains active.")
                _remove_quietly(PILLOW_FLAG)

        threading.Thread(target=_rebuild, daemon=True).start()

    def _queue_build_unit(self, wanted, flag_path):
        """Hand the queue to mempaper-build.service. True if it took it.

        The queue file is the whole instruction: the sudoers grant covers
        starting one fixed unit and nothing else, so what gets built is decided
        by a file the service user already owns rather than by an argument.
        """
        import json

        unit_file = '/etc/systemd/system/mempaper-build.service'
        if not os.path.exists(unit_file):
            return False

        queue_path = os.path.join(PROJECT_ROOT, 'cache', 'build-queue.json')
        try:
            os.makedirs(os.path.dirname(queue_path), exist_ok=True)
            with open(queue_path, 'w') as fh:
                json.dump({'jobs': [{'kind': 'rebuild', 'spec': f'{n}=={v}',
                                     'attempts': a} for n, v, a in wanted],
                           'restart_when_done': True}, fh)
        except OSError as exc:
            print(f"Could not write the build queue: {exc}")
            return False

        try:
            result = subprocess.run(
                ['sudo', '-n', 'systemctl', 'start', 'mempaper-build.service'],
                capture_output=True, text=True, timeout=30)
        except Exception as exc:
            print(f"Could not start the build unit: {exc}")
            return False

        if result.returncode != 0:
            # No grant yet, most likely. Leave the flag alone so the in-process
            # path still runs, and say why rather than failing silently.
            print(f"Build unit refused to start: "
                  f"{(result.stderr or '').strip() or result.returncode}")
            return False

        # The worker owns the queue now; two readers of the same work would
        # rebuild the same package twice against one virtualenv.
        _remove_quietly(flag_path)
        print(f"{len(wanted)} package(s) handed to mempaper-build.service")
        return True

    def _start_wheel_rebuild_if_needed(self, start=False):
        """Report what needs rebuilding, and with start=True begin doing it.

        Boot only reports. A rebuild costs hours on this hardware and is not a
        decision the device gets to make for its owner: the alternative to
        rebuilding is usually pinning a version whose published wheel already
        suits the CPU, which costs nothing and is the better answer whenever it
        exists. So the finding is surfaced and left there until someone asks for
        it - from the config page, or by calling this with start=True.

        Runs in the background: a source build takes tens of minutes per package
        on this hardware and the dashboard has to stay up meanwhile. A package
        that fails keeps its place in the flag with its attempt count raised, so
        a transient failure is retried on the next start while one that cannot
        build here stops after MAX_ATTEMPTS instead of rebuilding every boot.
        """
        from utils.wheel_platform import REBUILD_FLAG, parse_flag

        flag_path = os.path.join(PROJECT_ROOT, REBUILD_FLAG)
        if not os.path.exists(flag_path) or not os.path.exists(VENV_PIP):
            return
        try:
            with open(flag_path) as fh:
                wanted = parse_flag(fh.read())
        except OSError:
            return

        if not wanted:
            _remove_quietly(flag_path)
        elif not start:
            self._report_pending_wheels(wanted)
        # Hand it to the build unit if this device has one. That unit is a
        # control group of its own, so the restart that ends an update cannot
        # kill a build running inside it. A device whose permissions predate the
        # unit builds in this process instead: the same work, with none of the
        # survival.
        elif not self._queue_build_unit(wanted, flag_path):
            from services.wheel_rebuild import WheelRebuild
            # Kept on the app as well as emitted, because a rebuild outlives any
            # one page view: the browser reconnects after the restart that
            # started it, and the reader may reload or come back hours later.
            rebuild = WheelRebuild(wanted, flag_path, VENV_PIP, self._tell_signed_in)
            self._wheel_rebuild_state = rebuild.state
            threading.Thread(target=rebuild.run, daemon=True).start()

    def _report_pending_wheels(self, wanted):
        """Note the packages waiting for a rebuild; the config page offers the build."""
        from utils.wheel_platform import platform_tag
        target = platform_tag()
        self._wheel_rebuild_state = {
            'running': False, 'pending': [f'{n}=={v}' for n, v, _ in wanted],
            'target': target, 'total': len(wanted), 'index': 0,
            'completed': 0, 'current': None, 'rebuilt': [], 'failed': [],
            'log': [], 'events': [],
        }
        print(f"{len(wanted)} package(s) were built for a newer CPU than "
              f"this one; rebuild them from the config page when convenient")
        self._tell_signed_in('wheel_rebuild_pending',
                             {'packages': [n for n, _, _ in wanted], 'target': target})

    def _tell_signed_in(self, event, data):
        """Send an event to every signed-in browser, if there are any."""
        try:
            if getattr(self, 'socketio', None):
                self.socketio.emit(event, data, room='authenticated')
        except Exception:
            pass

    def _start_auto_update_scheduler(self):
        """One-shot timer scheduler for automatic updates.

        Uses threading.Timer so the process sleeps exactly until the next scheduled
        run — no polling loop, zero CPU between fires.
        """
        self._auto_update_timer = None
        self._auto_update_last_run = None   # date of last completed run
        self._last_logged_update_target = None
        # Set here rather than defined as a method: a config change reschedules
        # only where the scheduler was started.
        self._reschedule_auto_update = self._schedule_auto_update
        self._schedule_auto_update()

    def _next_auto_update(self):
        """The datetime of the next automatic update, or None if disabled / no days
        configured.  Searches up to 14 days ahead so gaps between allowed days are
        handled correctly, and skips any candidate that falls within 2 hours before
        the unattended-upgrades auto-reboot time."""
        if not self.config.get('auto_update_enabled', False):
            return None
        raw = self.config.get('auto_update_time', self.config.get('auto_update_hour', '03:00'))
        hour, minute = (int(part) for part in f'{raw}:0'.split(':')[:2])
        allowed = {_WEEKDAYS[day] for day in self.config.get('auto_update_days', ['mon', 'wed', 'fri'])
                   if day in _WEEKDAYS}
        now = datetime.datetime.now()
        first = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        candidates = [day for day in (first + datetime.timedelta(days=n) for n in range(14))
                      if day.weekday() in allowed and (day - now).total_seconds() > 5]
        if not candidates:
            return None
        reboot = read_reboot_time()
        if not in_reboot_window(hour, minute, reboot):
            return candidates[0]
        print(f"⚠️ Auto-update: {hour:02d}:{minute:02d} falls in the window before the "
              f"OS reboot at {reboot[0]:02d}:{reboot[1]:02d} — choose another time")
        return None

    def _schedule_auto_update(self):
        """Cancel any pending timer and arm a new one for the next run."""
        if self._auto_update_timer is not None:
            self._auto_update_timer.cancel()
            self._auto_update_timer = None
        target = self._next_auto_update()
        if target is None:
            print("🕐 Auto-update: no run to schedule — timer not set")
            return
        delay = (target - datetime.datetime.now()).total_seconds()
        self._auto_update_timer = threading.Timer(delay, self._run_auto_update)
        self._auto_update_timer.daemon = True
        self._auto_update_timer.start()
        # Every config save reschedules; only report when the target moves.
        if self._last_logged_update_target != target:
            self._last_logged_update_target = target
            wait = f'{delay / 86400:.1f} days' if delay >= 86400 else f'{delay / 3600:.1f}h'
            print(f"🕐 Auto-update scheduled for {target.strftime('%Y-%m-%d %H:%M')} (in {wait})")

    def _run_auto_update(self):
        """Upgrade the system packages, then mempaper if a newer release exists."""
        self._auto_update_timer = None
        now = datetime.datetime.now()
        busy = getattr(self, '_update_running', False) or getattr(self, '_apt_running', False)
        # A timer that fires twice on one day only reschedules.
        if self._auto_update_last_run != now.date() and not busy:
            self._auto_update_last_run = now.date()
            print(f"🔄 Auto-update triggered at {now.strftime('%Y-%m-%d %H:%M')}")
            try:
                if getattr(self, 'socketio', None):
                    self.socketio.emit('auto_update_started')
                self._auto_update_system_packages()
                self._auto_update_software()
            except Exception as e:
                print(f"⚠️ Auto-update error: {e}")

        # A service restart above ends this process before it gets here; the new
        # one schedules on startup.
        self._schedule_auto_update()

    def _auto_update_system_packages(self):
        """Upgrade the system packages and repair what an upgrade can break.

        Safe because python3/python3-dev/python3-venv are held via apt-mark hold,
        so the Python minor cannot change.

        full-upgrade is deliberately not here. It is the one apt operation allowed
        to remove packages, and the web route only runs it after simulating and
        refusing when the removal list touches a declared dependency or the Python
        the venv is built on. There is nobody at 05:00 to read that refusal.
        """
        pillow_before = installed_versions(PILLOW_NATIVE_DEPS)
        # The service runs under ProtectSystem=strict and sudo inherits its
        # read-only namespace, so apt cannot write until these are remounted.
        # Only needed where the device has no mempaper-apt unit yet.
        apt_mounts = remount_for_apt()
        try:
            try:
                _upgrade_packages()
            except Exception as e:
                print(f"⚠️ Auto-update: system packages update failed (non-fatal): {e}")

            # An upgrade that moves a library Pillow was compiled against leaves
            # it linked to something no longer installed, and one can drift a
            # pinned package off the version apt-requirements.txt declares.
            # Neither announces itself.
            try:
                flag_pillow_rebuild(PROJECT_ROOT, pillow_before, _print_indented)
            except Exception as e:
                print(f"⚠️ Auto-update: Pillow dependency check skipped: {e}")
            try:
                _reconcile_packages()
            except Exception as e:
                print(f"⚠️ Auto-update: package reconcile skipped: {e}")
        finally:
            restore_mounts(apt_mounts)

    def _auto_update_software(self):
        """Check out the latest release and restart, if it is not the current one."""
        try:
            _git('fetch', '--tags', '--force', timeout=60)
            tags = _git('tag', '-l', '--sort=-version:refname').split()
            if not tags:
                print("⚠️ Auto-update: no tags found, skipping software update")
                return
            latest = tags[0]
            try:
                current = _git('describe', '--tags', '--exact-match', 'HEAD').strip()
            except subprocess.CalledProcessError:
                current = None
            if current == latest:
                print(f"✅ Auto-update: already on latest release ({latest}), skipping")
                return

            print(f"🔄 Auto-update: upgrading from {current} to {latest}...")
            if self._install_release(current, latest):
                print(f"✅ Auto-update: upgraded to {latest}. Restarting service...")
                self._restart_for_release(latest)
        except Exception as e:
            print(f"⚠️ Auto-update: software update failed: {e}")

    def _install_release(self, current, latest):
        """Check out a release with its dependencies. False if it was rolled back."""
        deps_changed, apt_deps_changed, pillow_changed = changed_dependencies(latest)
        _git('reset', '--hard')
        _git('checkout', f'refs/tags/{latest}')

        # First: the reconcile below reads root's copy of apt-requirements.txt.
        try:
            with _apt_mounts():
                refresh_root_helpers(PROJECT_ROOT, self.translations, _print_indented)
        except Exception as e:
            print(f"⚠️ Auto-update: helper refresh skipped: {e}")

        if apt_deps_changed and os.path.exists(os.path.join(PROJECT_ROOT, 'apt-requirements.txt')):
            with _apt_mounts():
                run_apt_step('reconcile')

        installed = not deps_changed or _install_requirements()
        if not installed:
            print("⚠️ Auto-update: pip install failed, rolling back...")
            _git('checkout', current or 'HEAD~1')
        if pillow_changed:
            with open(PILLOW_FLAG, 'w') as f:
                f.write('1')
        return installed

    def _restart_for_release(self, tag):
        """Restart the service once the e-ink display is idle."""
        print("⏳ Auto-update: waiting for e-ink display to finish...")
        if self._display_worker_lock.acquire(timeout=150):
            self._display_worker_lock.release()
            print("✅ Auto-update: display idle — safe to restart")
        else:
            print("⚠️ Auto-update: display lock timeout after 150s — restarting anyway")
        if getattr(self, 'socketio', None):
            self.socketio.emit('service_restarting', {
                'reason': 'auto_update', 'tag': tag, 'estimated_seconds': 25})
            time.sleep(1)
        restart_now()


def _remove_quietly(path):
    """Delete a file that may already be gone."""
    try:
        os.remove(path)
    except OSError:
        pass


def _print_indented(line, header=False):
    """Log a line that one of the update steps reports."""
    print(f"   {line}")


def _git(*args, timeout=None):
    """Run git in the project folder and return its output; raises if it fails."""
    return subprocess.run(['git', *args], cwd=PROJECT_ROOT, capture_output=True,
                          text=True, timeout=timeout, check=True).stdout


@contextlib.contextmanager
def _apt_mounts():
    """What apt and root's helpers write to, writable for the duration."""
    mounts = remount_for_apt()
    try:
        yield
    finally:
        restore_mounts(mounts)


def _apt_step(step):
    """Run an apt step; returns its exit code and the lines it printed."""
    lines = []
    return run_apt_step(step, lambda line, header=False: lines.append(line)), lines


def _upgrade_packages():
    """apt update and upgrade.

    No timeout on either step. Killing apt is what leaves dpkg mid-transaction;
    the unit runs each step to the end on its own, and repairs an earlier
    interrupted one first.
    """
    for step in ('update', 'upgrade'):
        code, lines = _apt_step(step)
        if code != 0:
            raise RuntimeError(f"apt {step} exited {code} - "
                               f"{' / '.join(lines[-3:]) or 'no output'}")
    print("✅ Auto-update: system packages upgraded")


def _reconcile_packages():
    """Bring the declared packages back to the versions they are pinned to."""
    if not os.path.exists('/usr/local/bin/mempaper-apt-install'):
        return
    code, lines = _apt_step('reconcile')
    if code != 0:
        print("⚠️ Auto-update: declared packages could not be "
              "reconciled after the upgrade")
    for line in lines:
        if line.startswith(('📌', '🔓', '⚠️', '❌')):
            _print_indented(line)


def _install_requirements():
    """pip install the declared requirements. False if pip failed."""
    requirements = os.path.join(PROJECT_ROOT, 'requirements.txt')
    if not os.path.exists(VENV_PIP) or not os.path.exists(requirements):
        return True
    from utils.mounts import swap_for_build
    with swap_for_build():
        return subprocess.run([VENV_PIP, 'install', '-r', requirements], cwd=PROJECT_ROOT,
                              capture_output=True, timeout=600).returncode == 0
