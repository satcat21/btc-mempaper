"""Startup check that every declared apt and pip package is installed, and that
the hotspot tools still accept the syntax the app gives them.
"""
from utils.apt_requirements import package_names, parse_apt_requirements, pinned_versions
from utils.apt_run import run_apt_step
from utils.mounts import swap_for_build
from utils.paths import PROJECT_ROOT
import contextlib
import os
import subprocess
import tempfile

_APT_REQUIREMENTS = os.path.join(PROJECT_ROOT, 'apt-requirements.txt')
_PIP_REQUIREMENTS = os.path.join(PROJECT_ROOT, 'requirements.txt')
_VENV_PIP = os.path.join(PROJECT_ROOT, '.venv', 'bin', 'pip')
# Installs from apt-requirements.txt and takes no arguments. A plain
# 'apt-get install' is not in sudoers and would wait for a password.
_APT_WRAPPER = '/usr/local/bin/mempaper-apt-install'

_NFT_SAMPLE = (
    'table inet mempaper_healthcheck {\n'
    '    chain input {\n'
    '        type filter hook input priority 0;\n'
    '        iifname "lo" accept\n'
    '    }\n'
    '}\n'
)
_DNSMASQ_SAMPLE = 'interface=lo\nbind-dynamic\ndhcp-range=10.255.255.10,10.255.255.100,12h\n'


def _query(argv):
    """The lines a package query printed, or None if it could not run.

    The exit code is not checked: dpkg-query also fails when only some of the
    names are unknown, and the known ones are still on stdout.
    """
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    except (subprocess.SubprocessError, OSError):
        return None
    return (result.stdout or '').splitlines()


def _normalised(name):
    return name.strip().lower().replace('-', '_')


class DependencyHealthMixin:
    """The startup check of packages and hotspot tools."""

    @staticmethod
    def _missing_apt_packages(pkgs):
        """Which of `pkgs` dpkg does not currently have installed.

        '${Status}' is three fields - want, error flag, state. The state says
        whether the files are on disk: a removed but not purged package still
        has a name. The want flag is ignored, because it is 'hold' for a held
        package. The error flag must be 'ok', so that a package needing repair
        is reported.

        Returns [] when the query itself fails, so an unreadable dpkg database
        does not trigger an install run on a guess.
        """
        pkgs = list(pkgs)
        lines = _query(['dpkg-query', '-W', '-f=${Package} ${Status}\\n', *pkgs])
        if lines is None:
            return []
        installed = {line.split(' ', 1)[0] for line in lines if line.endswith(' ok installed')}
        return [p for p in pkgs if p not in installed]

    @staticmethod
    def _drifted_pins(wanted):
        """Which pinned packages are installed at a version other than the pin.

        `wanted` is {name: version}. A package that is not installed is left to
        the missing-package check. A device drifts when a release pins a package
        it already has, or when a hold is lost.
        """
        if not wanted:
            return []
        drifted = []
        for line in _query(['dpkg-query', '-W', '-f=${Package} ${Status} ${Version}\\n', *wanted]) or ():
            parts = line.split()
            if len(parts) >= 5 and parts[3] == 'installed' and parts[4] != wanted.get(parts[0], parts[4]):
                drifted.append(parts[0])
        # A pin the archive no longer offers cannot be reached. Calling it drift
        # would start an install on every boot that fails the same way each time.
        return [n for n in drifted if DependencyHealthMixin._apt_offers(n, wanted[n])]

    @staticmethod
    def _apt_offers(name, version):
        """Whether the local apt index has `version` of `name`. True when unsure."""
        lines = _query(['apt-cache', 'madison', name])
        if lines is None:
            return True
        rows = (line.split('|') for line in lines)
        return version in {cols[1].strip() for cols in rows if len(cols) >= 2}

    def _run_dependency_health_check(self):
        """Verify that all required apt and pip packages are installed.

        Runs at startup in a background thread. The check itself is fast; it
        only installs when something is actually missing.
        """
        if os.name == 'nt':
            return

        self._check_apt_packages()
        self._check_pip_packages()

        # An apt package can lose compatibility with a security update. These
        # validate syntax only: neither touches the live firewall or binds a
        # socket. Image encoding needs no check, as a fault there shows on the
        # first render.
        issues = [issue for issue in (self._check_nftables_syntax(),
                                      self._check_dnsmasq_syntax()) if issue]
        self._dependency_health_issues = issues or None

    def _check_apt_packages(self):
        """Install any apt packages listed in apt-requirements.txt but missing."""
        try:
            entries = parse_apt_requirements(_APT_REQUIREMENTS)
            names = package_names(entries)
            if not names:
                return
            missing = self._missing_apt_packages(names)
            pins = pinned_versions(entries)
            drifted = self._drifted_pins(pins)
            if not missing and not drifted:
                print('✅ Dependency check: all apt packages present at declared versions')
                return

            if missing:
                print(f'📦 Dependency check: missing apt packages: {", ".join(missing)}')
            if drifted:
                print(f'📌 Dependency check: pinned to another version: {", ".join(drifted)}')
            self._reconcile_apt_packages(missing, drifted, pins)
        except Exception as e:
            print(f'⚠️ Dependency check (apt): {e}')

    def _reconcile_apt_packages(self, missing, drifted, pins):
        """Run the scoped apt wrapper, then re-query to confirm it actually converged."""
        subprocess.run(['sudo', 'mount', '-o', 'remount,rw', '/'], timeout=10, capture_output=True)
        if not os.path.exists(_APT_WRAPPER):
            # With an absolute path: the reader is logged in as an admin, while
            # the repo is in the home of the service user, which cannot sudo.
            user = os.environ.get('USER', 'mempaper')
            print(f'⚠️ Dependency check: {_APT_WRAPPER} is missing — over SSH, run: '
                  f'cd {PROJECT_ROOT} && sudo bash tools/install_permissions.sh {user}')
            return

        # Without a timeout: killing a slow reconcile would leave dpkg
        # mid-transaction.
        output = []
        run_apt_step('reconcile', lambda line, header=False: output.append(line))
        # The exit code does not tell a failed install (stale index, one
        # unavailable package, no sudoers entry) from a good one.
        still_missing = self._missing_apt_packages(missing)
        still_drifted = self._drifted_pins({name: pins[name] for name in drifted})
        if not still_missing and not still_drifted:
            print(f'📦 Dependency check: reconciled {", ".join(missing + drifted)}')
            return

        if still_missing:
            print(f'❌ Dependency check: still missing after install: {", ".join(still_missing)}')
        if still_drifted:
            print(f'❌ Dependency check: could not pin: {", ".join(still_drifted)} '
                  '(is that version still in the archive?)')
        for line in [text for text in output if text.strip()][-5:]:
            print(f'   apt: {line}')

    def _check_pip_packages(self):
        """Install any requirements.txt packages missing from the venv."""
        if not os.path.exists(_VENV_PIP) or not os.path.exists(_PIP_REQUIREMENTS):
            return
        try:
            missing = self._missing_pip_packages(self._installed_pip_names())
            if not missing:
                print('✅ Dependency check: all pip packages present')
                return

            print(f'📦 Dependency check: missing pip packages: {", ".join(missing)}')
            # A missing package with no wheel for this platform is a source
            # build, which is what the swap file is kept for.
            with swap_for_build():
                result = subprocess.run(
                    [_VENV_PIP, 'install', '--disable-pip-version-check', *missing],
                    capture_output=True, timeout=600)
            if result.returncode == 0:
                print('📦 Dependency check: pip packages installed — restart recommended')
            else:
                print('⚠️ Dependency check: pip install failed')
        except Exception as e:
            print(f'⚠️ Dependency check (pip): {e}')

    @staticmethod
    def _installed_pip_names():
        """The normalised names of everything installed in the venv."""
        # Without --disable-pip-version-check pip asks PyPI for a newer release,
        # which right after boot waits out the whole timeout.
        result = subprocess.run(
            [_VENV_PIP, 'list', '--format=freeze', '--disable-pip-version-check'],
            capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            return set()
        return {_normalised(line.split('==', 1)[0]) for line in result.stdout.splitlines() if '==' in line}

    @staticmethod
    def _missing_pip_packages(installed):
        """The requirement lines whose package is not installed in the venv."""
        missing = []
        with open(_PIP_REQUIREMENTS, encoding='utf-8') as f:
            for raw in f:
                line = raw.split('#')[0].strip()
                name = _normalised(line.split('==')[0].split('>=')[0].split('[')[0])
                if name and name not in installed:
                    missing.append(line)
        return missing

    def _check_nftables_syntax(self):
        """Syntax-check a throwaway nftables ruleset. Returns an issue dict, or None if OK."""
        return self._check_syntax('nftables rule syntax',
                                  ['sudo', 'nft', '-c', '-f', '-'], stdin=_NFT_SAMPLE)

    def _check_dnsmasq_syntax(self):
        """Syntax-check a throwaway dnsmasq config. Returns an issue dict, or None if OK."""
        name = 'dnsmasq config syntax'
        path = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', suffix='.conf', delete=False) as tf:
                path = tf.name
                tf.write(_DNSMASQ_SAMPLE)
            return self._check_syntax(name, ['dnsmasq', '--test', f'--conf-file={path}'])
        except OSError as e:
            return {'name': name, 'detail': str(e)}
        finally:
            if path:
                with contextlib.suppress(OSError):
                    os.remove(path)

    @staticmethod
    def _check_syntax(name, argv, stdin=None):
        try:
            result = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                                    errors='replace', timeout=30)  # the device is busy at startup
        except Exception as e:
            print(f'⚠️ Dependency check ({name}): {e}')
            return {'name': name, 'detail': str(e)}
        if result.returncode != 0:
            detail = result.stderr.strip()[:200]
            print(f'⚠️ Dependency check: {name} check failed: {detail}')
            return {'name': name, 'detail': detail}
        print(f'✅ Dependency check: {name} OK')
        return None
