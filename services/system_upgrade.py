"""The apt runs offered on the settings page: system update and full upgrade."""
from utils.apt_requirements import package_names, parse_apt_requirements, pinned_versions
from utils.apt_run import (APT_WRITABLE_MOUNTS, PILLOW_NATIVE_DEPS, flag_pillow_rebuild,
                           installed_versions, line_emitter, mount_is_readonly,
                           protected_packages, restore_mounts, run_apt_step, run_postinstall,
                           simulate_dist_upgrade, simulate_dist_upgrade_detailed)
from utils.paths import PROJECT_ROOT
from utils.session_emit import emit_to_sessions
import os
import subprocess

APT_REQUIREMENTS = os.path.join(PROJECT_ROOT, 'apt-requirements.txt')
APT_INSTALL_WRAPPER = '/usr/local/bin/mempaper-apt-install'
POSTINSTALL_WRAPPER = '/usr/local/bin/mempaper-postinstall'


class _RunFailed(Exception):
    """The run cannot go on; the message is for the user."""


class _AptRun:
    """What every apt run needs around its own steps.

    Makes the filesystems apt writes to writable and restores them, schedules a
    Pillow rebuild when a library it links against has moved, and reports the
    end of the run. Subclasses implement _packages().
    """

    def __init__(self, app):
        self.app = app
        self._opened = []
        self._libraries_before = None

    def _emit(self, event, data):
        emit_to_sessions(self.app, event, data)

    def _emitter(self, phase):
        return line_emitter(self._emit, 'apt_output', phase)

    def _say(self, phase, line, header=True):
        self._emitter(phase)(line, header=header)

    def _text(self, key, default):
        return self.app.translations.get(key, default)

    def _step(self, step, phase, label):
        """Announce and run one apt step; returns its exit code."""
        self._say(phase, label)
        return run_apt_step(step, self._emitter(phase))

    def _packages(self):
        raise NotImplementedError

    def run(self):
        from mempaper_app import _safe_error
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
                                    'error': _safe_error(e, 'System update error')})
        finally:
            # A run that stopped early has still changed packages. Its log line
            # is lost, as the page stops listening on apt_done, but the flag
            # file is what schedules the rebuild.
            try:
                self._check_pillow()
            except Exception:
                pass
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
                                                      'Installing mempaper dependencies...')) != 0:
            self._say('deps', self._text('mempaper_deps_warning',
                                         'Warning: some mempaper dependencies failed to install'))


class SystemUpdate(_AptRun):
    """apt update and apt upgrade, which never removes a package."""

    def _packages(self):
        for step, label in (
                ('update', self._text('fetching_package_list', 'Fetching package list (apt update)...')),
                ('upgrade', self._text('installing_upgrades', 'Installing upgrades (apt upgrade)...'))):
            code = self._step(step, step, label)
            if code != 0:
                raise _RunFailed(f'apt {step} failed (exit code {code})')
        if package_names(parse_apt_requirements(APT_REQUIREMENTS)):
            self._reconcile()
        self._check_pillow()


class FullUpgrade(_AptRun):
    """apt update → upgrade → full-upgrade → autoremove, then reconcile.

    The sequence the maintainer would run by hand, with three things a hand run
    does not get: a refusal if the resolver wants to remove something mempaper
    depends on, a re-pin pass so declared versions survive the upgrade, and a
    check at the end that nothing is left to upgrade.
    """

    def _packages(self):
        if self._step('update', 'update', self._text('fetching_package_list',
                                                     'Fetching package list (apt update)...')) != 0:
            raise _RunFailed('apt update failed')
        # The ordinary upgrade first. It cannot remove anything, so a refusal
        # below still leaves the device with its security updates.
        if self._step('upgrade', 'upgrade', self._text('installing_upgrades',
                                                       'Installing upgrades (apt upgrade)...')) != 0:
            raise _RunFailed('apt upgrade failed')
        self._full_upgrade()
        if self._step('autoremove', 'autoremove', self._text(
                'removing_orphans', 'Removing packages nothing needs any more (apt autoremove)...')) != 0:
            # Not fatal, as nothing needs an orphan gone, but a failure that
            # leaves the disk full should not look like a clean sweep.
            self._say('autoremove', 'Warning: apt autoremove did not complete cleanly')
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

    def _full_upgrade(self):
        """Run the full upgrade, unless it would remove something protected."""
        self._say('fullupgrade', self._text('checking_full_upgrade',
                                            'Checking what a full upgrade would change...'))
        upgrade, install, remove, error = simulate_dist_upgrade()
        if error:
            raise _RunFailed(f'Could not simulate full upgrade: {error}')
        if not (upgrade or install or remove):
            self._say('fullupgrade', self._text('nothing_further', 'Nothing further to upgrade.'))
            return
        blocked = sorted(set(remove) & protected_packages())
        if blocked:
            # apt is willing to remove these to satisfy a dependency, and
            # mempaper does not survive it.
            self._say('fullupgrade', 'Refusing: a full upgrade would remove packages '
                                     'mempaper depends on: ' + ', '.join(blocked))
            raise _RunFailed('Full upgrade refused — it would remove: ' + ', '.join(blocked)
                             + '. The ordinary upgrade was applied. Resolve this over SSH.')
        if remove:
            self._say('fullupgrade', 'Will remove: ' + ', '.join(sorted(remove)))
        if self._step('full-upgrade', 'fullupgrade', self._text(
                'running_full_upgrade', 'Running full upgrade (apt full-upgrade)...')) != 0:
            raise _RunFailed('apt full-upgrade failed')

    def _report_unreconciled(self):
        """Name what dpkg still lacks, which the exit code does not say."""
        entries = parse_apt_requirements(APT_REQUIREMENTS)
        missing = self.app._missing_apt_packages(package_names(entries))
        drifted = self.app._drifted_pins(pinned_versions(entries))
        if missing:
            self._say('deps', 'Warning: declared but not installed: ' + ', '.join(missing))
        if drifted:
            self._say('deps', 'Warning: pinned to another version: ' + ', '.join(drifted))

    def _verify(self):
        """Ask apt again whether anything is outstanding."""
        upgrade, install, remove, error = simulate_dist_upgrade()
        if error:
            self._say('verify', f'Could not verify final state: {error}')
        elif upgrade or install or remove:
            self._say('verify', f'Still outstanding: {len(upgrade)} to upgrade, {len(install)} to install, '
                                f'{len(remove)} to remove. Held packages account for this when the '
                                f'held version blocks a dependency.')
            if upgrade:
                self._say('verify', 'Held back: ' + ', '.join(sorted(upgrade)), header=False)
        else:
            self._say('verify', self._text(
                'system_fully_upgraded',
                'System fully upgraded — nothing further to install, upgrade or remove.'))


def upgrade_preview():
    """What a full upgrade would change, for the confirmation dialog.

    A full upgrade resolves dependency changes by removing packages, and the
    user approving it deserves to see which ones before rather than after. Every
    package is named and versioned rather than counted: an upgrade that moves a
    font and one that moves the kernel have the same counts.
    """
    upgrade, install, remove, error = simulate_dist_upgrade_detailed()
    if error:
        return {'success': False, 'message': error}

    def by_name(packages):
        return sorted(packages, key=lambda p: p['name'])

    return {
        'success': True,
        'upgrade': by_name(upgrade),
        'install': by_name(install),
        'remove': by_name(remove),
        # Non-empty means the run will refuse, so the dialog can say so up
        # front instead of offering a button that aborts.
        'blocked': sorted({p['name'] for p in remove} & protected_packages()),
        'pinned': pinned_versions(parse_apt_requirements(APT_REQUIREMENTS)),
    }
