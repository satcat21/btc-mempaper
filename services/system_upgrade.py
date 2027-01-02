"""The full system upgrade offered on the settings page, and its preview."""
from utils.apt_requirements import package_names, parse_apt_requirements, pinned_versions
from utils.apt_run import (APT_UNIT_FILE, APT_WRITABLE_MOUNTS, PILLOW_NATIVE_DEPS, flag_pillow_rebuild,
                           installed_versions, line_emitter, mount_is_readonly,
                           package_list_time,
                           protected_packages, restore_mounts, run_apt_step, run_postinstall,
                           simulate_dist_upgrade, simulate_dist_upgrade_detailed)
from utils.errors import safe_error
from utils.paths import PROJECT_ROOT
from utils.session_emit import emit_to_sessions
from utils.atomic_io import atomic_write_json
import contextlib
import json
import os
import subprocess
import time

APT_REQUIREMENTS = os.path.join(PROJECT_ROOT, 'apt-requirements.txt')
APT_INSTALL_WRAPPER = '/usr/local/bin/mempaper-apt-install'
POSTINSTALL_WRAPPER = '/usr/local/bin/mempaper-postinstall'


# The last simulation, with what it depended on. It takes apt about half a minute
# on a Pi Zero, and the answer only changes when one of these does.
SIMULATION_FILE = os.path.join(PROJECT_ROOT, 'cache', 'upgrade_simulation.json')
_APT_INPUTS = ('/var/lib/dpkg/status', '/var/lib/apt/lists', '/var/lib/apt/extended_states',
               '/etc/apt/sources.list', '/etc/apt/sources.list.d', '/etc/apt/preferences',
               '/etc/apt/preferences.d', '/etc/apt/apt.conf.d')
MAX_LIST_AGE = 24 * 3600


def _apt_state():
    state = []
    for path in _APT_INPUTS:
        try:
            info = os.stat(path)
            state.append([info.st_mtime_ns, info.st_size])
        except OSError:
            state.append(None)
    return state


def _stored_simulation():
    """The last result, or None if the packages or lists changed since."""
    try:
        with open(SIMULATION_FILE, encoding='utf-8') as f:
            stored = json.load(f)
        if stored['state'] == _apt_state():
            return stored['upgrade'], stored['install'], stored['remove'], None
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _simulate(low_priority=False):
    """Simulate a full upgrade and store the result; see simulate_dist_upgrade_detailed."""
    state = _apt_state()
    upgrade, install, remove, error = simulate_dist_upgrade_detailed(low_priority)
    if not error:
        with contextlib.suppress(OSError):
            atomic_write_json(SIMULATION_FILE, {'state': state, 'upgrade': upgrade,
                                                'install': install, 'remove': remove})
    return upgrade, install, remove, error


def _list_is_old():
    refreshed = package_list_time()
    # A device without a clock battery can have a file dated ahead of it.
    return refreshed is None or not 0 <= time.time() - refreshed < MAX_LIST_AGE


def preview_is_ready():
    """Whether upgrade_preview() can answer without running apt."""
    return not _list_is_old() and _stored_simulation() is not None


class _RunFailed(Exception):
    """The run cannot go on; the message is for the user."""


class FullUpgrade:
    """apt update → upgrade → full-upgrade → autoremove, then reconcile.

    The sequence the maintainer would run by hand, with what a hand run does not
    get: the filesystems apt writes to made writable and restored, a refusal if
    the resolver wants to remove something mempaper depends on, a re-pin pass so
    declared versions survive the upgrade, a Pillow rebuild scheduled when a
    library it links against has moved, and a check at the end that nothing is
    left to upgrade.
    """

    def __init__(self, app):
        self.app = app
        self._opened = []
        self._libraries_before = None

    def _emit(self, event, data):
        emit_to_sessions(self.app, event, data)

    def _emitter(self, phase):
        return line_emitter(self._emit, 'apt_output', phase,
                            self.app.config.get('language', 'en'))

    def _say(self, phase, line, header=True):
        self._emitter(phase)(line, header=header)

    def _text(self, key, default, **values):
        return self.app.translations.get(key, default).format(**values)

    def _step(self, step, phase, label):
        """Announce and run one apt step; returns its exit code."""
        self._say(phase, label)
        return run_apt_step(step, self._emitter(phase))

    def run(self):
        self.app._apt_running = True
        try:
            self._open_filesystems()
            # Before the first apt command: an ordinary upgrade moves the
            # libraries Pillow links against as readily as a full one does.
            self._libraries_before = installed_versions(PILLOW_NATIVE_DEPS)
            self._packages()
            self._emit('apt_done', {'success': True})
        except _RunFailed as failure:
            self._emit('apt_done', {'success': False, 'error': str(failure)})
        except Exception as e:
            self._emit('apt_done', {'success': False,
                                    'error': safe_error(e, 'System update error')})
        finally:
            # A run that stopped early has still changed packages. Its log line
            # is lost, as the page stops listening on apt_done, but the flag
            # file is what schedules the rebuild.
            with contextlib.suppress(Exception):
                self._check_pillow()
            if self._opened:
                self._say('cleanup', self._text('restoring_readonly', 'Restoring read-only filesystem...'))
                restore_mounts(self._opened)
            self.app._apt_running = False

    def _open_filesystems(self):
        targets = [t for t in APT_WRITABLE_MOUNTS if mount_is_readonly(t)]
        if targets:
            self._say('prepare', self._text('remounting_filesystem', 'Remounting filesystem...'))
        for target in targets:
            if subprocess.call(['sudo', 'mount', '-o', 'remount,rw', target]) != 0:
                raise _RunFailed(self._text('remount_failed', 'Failed to remount filesystem read-write'))
            self._opened.append(target)

    def _check_pillow(self):
        """Schedule a Pillow rebuild if needed; only the first call looks."""
        before, self._libraries_before = self._libraries_before, None
        if before is not None:
            flag_pillow_rebuild(PROJECT_ROOT, before, self._emitter('deps'))

    def _reconcile(self):
        """Install what apt-requirements.txt declares, at its pinned versions.

        Through the mempaper-apt-install wrapper, which the sudoers file grants;
        it grants no 'apt-get install' with a package list.
        """
        if self._step('reconcile', 'deps', self._text('installing_mempaper_deps',
                                                      'Checking the system packages mempaper needs...')) != 0:
            self._say('deps', self._text('mempaper_deps_warning',
                                         'Warning: some system packages mempaper needs '
                                         'could not be installed'))

    def _failed(self, command):
        return _RunFailed(self._text('command_failed', '{command} failed, see the log for details',
                                     command=command))

    def _packages(self):
        if self._step('update', 'update', self._text('fetching_package_list',
                                                     'Fetching package list (apt update)...')) != 0:
            raise self._failed('apt update')
        # The ordinary upgrade first. It cannot remove anything, so a refusal
        # below still leaves the device with its security updates.
        if self._step('upgrade', 'upgrade', self._text('installing_upgrades',
                                                       'Installing upgrades (apt upgrade)...')) != 0:
            raise self._failed('apt upgrade')
        self._full_upgrade()
        if self._step('autoremove', 'autoremove', self._text(
                'removing_orphans', 'Removing packages nothing needs any more (apt autoremove)...')) != 0:
            # Not fatal, as nothing needs an orphan gone, but a failure that
            # leaves the disk full should not look like a clean sweep.
            self._say('autoremove', self._text(
                'autoremove_failed', 'Warning: packages nothing needs any more could not all be removed'))
        # Last, because autoremove can take out a declared package nothing else
        # depends on, and a full upgrade can move a pinned one off its pin.
        if os.path.exists(APT_INSTALL_WRAPPER):
            self._reconcile()
            self._report_unreconciled()
        if os.path.exists(POSTINSTALL_WRAPPER):
            run_postinstall(POSTINSTALL_WRAPPER, self.app.translations, self._emitter('deps'))
        # After the reconcile too, which can itself move a native library.
        self._check_pillow()
        self._verify()

    def _unknown_changes(self, error):
        return self._text('upgrade_preview_failed',
                          'Could not determine what a full upgrade would change') + f': {error}'

    def _full_upgrade(self):
        """Run the full upgrade, unless it would remove something protected."""
        self._say('fullupgrade', self._text('checking_full_upgrade',
                                            'Checking what a full upgrade would change...'))
        upgrade, install, remove, error = simulate_dist_upgrade()
        if error:
            raise _RunFailed(self._unknown_changes(error))
        if not (upgrade or install or remove):
            self._say('fullupgrade', self._text('nothing_further', 'Nothing further to upgrade.'))
            return
        blocked = sorted(set(remove) & protected_packages())
        if blocked:
            # apt is willing to remove these to satisfy a dependency, and
            # mempaper does not survive it.
            raise _RunFailed(
                self._text('full_upgrade_blocked', 'This full upgrade would remove packages mempaper '
                           'depends on, so it will not be run') + f': {", ".join(blocked)}. '
                + self._text('ordinary_upgrade_applied',
                             'The ordinary upgrades (apt upgrade) are installed.'))
        if remove:
            self._say('fullupgrade', self._names('will_be_removed', 'Will be removed', remove))
        if self._step('full-upgrade', 'fullupgrade', self._text(
                'running_full_upgrade', 'Running full upgrade (apt full-upgrade)...')) != 0:
            raise self._failed('apt full-upgrade')

    def _report_unreconciled(self):
        """Name what dpkg still lacks, which the exit code does not say."""
        entries = parse_apt_requirements(APT_REQUIREMENTS)
        missing = self.app._missing_apt_packages(package_names(entries))
        drifted = self.app._drifted_pins(pinned_versions(entries))
        if missing:
            self._say('deps', self._text('packages_still_missing', 'Warning: could not be installed: {names}',
                                         names=', '.join(missing)))
        if drifted:
            self._say('deps', self._text('packages_still_other_version',
                                         'Warning: still not at the required version: {names}',
                                         names=', '.join(drifted)))

    def _names(self, key, default, packages):
        return self._text(key, default) + ': ' + ', '.join(sorted(packages))

    def _verify(self):
        """Ask apt again whether anything is outstanding."""
        # Stored, so that the next check on the settings page answers at once.
        *changes, error = _simulate()
        upgrade, install, remove = ([p['name'] for p in packages] for packages in changes)
        if error:
            self._say('verify', self._unknown_changes(error))
        elif upgrade or install or remove:
            self._say('verify', self._text(
                'upgrades_left', 'Not everything could be upgraded. Packages that mempaper keeps '
                'at a fixed version can be the reason.'))
            for key, default, packages in (('to_upgrade', 'to upgrade', upgrade),
                                           ('to_install', 'to install', install),
                                           ('to_remove', 'to remove', remove)):
                if packages:
                    self._say('verify', self._names(key, default, packages), header=False)
        else:
            self._say('verify', self._text(
                'system_fully_upgraded',
                'System fully upgraded — nothing further to install, upgrade or remove.'))


def upgrade_preview(low_priority=False):
    """What a full upgrade would change, for the confirmation dialog.

    Refreshes a package list older than a day first. If that fails, as it does
    without a network, the answer is based on the list there is, and
    'list_time' tells how old that one is.

    A full upgrade resolves dependency changes by removing packages, and the
    user approving it deserves to see which ones before rather than after. Every
    package is named and versioned rather than counted: an upgrade that moves a
    font and one that moves the kernel have the same counts.
    """
    if _list_is_old() and os.path.exists(APT_UNIT_FILE):
        run_apt_step('update')
    upgrade, install, remove, error = _stored_simulation() or _simulate(low_priority)
    if error:
        return {'success': False, 'message': error}

    def by_name(packages):
        return sorted(packages, key=lambda p: p['name'])

    return {
        'success': True,
        'list_time': package_list_time(),
        'upgrade': by_name(upgrade),
        'install': by_name(install),
        'remove': by_name(remove),
        # Non-empty means the run will refuse, so the dialog can say so up
        # front instead of offering a button that aborts.
        'blocked': sorted({p['name'] for p in remove} & protected_packages()),
        'pinned': pinned_versions(parse_apt_requirements(APT_REQUIREMENTS)),
    }
