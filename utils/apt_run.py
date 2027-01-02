"""Running apt and the root-owned helpers on the device's behalf.

Shared by the update routes, the scheduled updater and the startup dependency
check. Progress is reported through a say(line, header=False) callback, so
nothing here knows about sockets or requests.
"""
from utils.apt_requirements import package_names, parse_apt_requirements
from utils.errors import safe_error
from utils.mounts import remount_readonly
from utils.paths import PROJECT_ROOT
from utils.script_messages import translate_script_line
import contextlib
import os
import re
import subprocess
import time

# Mounts apt's post-install hooks write to, remounted read-write for an apt run:
# mempaper.service runs under ProtectSystem=strict, and 'sudo apt' inherits that
# read-only namespace. /boot/firmware takes the initramfs; /run takes a kernel
# hook's /var/run/reboot-required. If a hook cannot write, dpkg leaves the
# package unconfigured and every later apt run fails. Shared by both apt routes.
APT_WRITABLE_MOUNTS = ('/', '/boot/firmware', '/run')


def mount_is_readonly(mount_point):
    """True when this process sees mount_point mounted read-only."""
    try:
        with open('/proc/mounts') as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == mount_point:
                    return 'ro' in parts[3].split(',')
    except OSError:
        pass
    return False


def remount_for_apt():
    """Remount APT_WRITABLE_MOUNTS read-write; return those to restore after."""
    remounted = []
    for target in APT_WRITABLE_MOUNTS:
        if mount_is_readonly(target):
            if subprocess.call(['sudo', 'mount', '-o', 'remount,rw', target],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
                remounted.append(target)
            else:
                print(f"⚠️ Could not remount {target} read-write")
    return remounted


def restore_mounts(remounted):
    """Put back read-only what remount_for_apt() opened."""
    for target in reversed(remounted):
        remount_readonly(target)


# apt steps run in mempaper-apt@<step>.service, not as children of this process.
# As a child, apt wrote into a pipe this worker read; when gunicorn replaced the
# worker mid-upgrade the pipe closed and dpkg died half-way, blocking every later
# apt run. The unit is its own cgroup, so nothing here can kill it, and its
# runner repairs an interrupted dpkg before each step. Installed by
# install_permissions.sh; until a device has it, the old direct path is used.
APT_RUNNER = '/usr/local/bin/mempaper-apt-run'
APT_UNIT_FILE = '/etc/systemd/system/mempaper-apt@.service'
APT_STATE_DIR = '/run/mempaper-apt'
APT_STEPS = {
    'update': ['apt-get', 'update'],
    'upgrade': ['apt-get', 'upgrade', '-y'],
    'full-upgrade': ['apt-get', 'dist-upgrade', '-y'],
    'autoremove': ['apt-get', 'autoremove', '-y'],
    'reconcile': ['/usr/local/bin/mempaper-apt-install'],
}


def _apt_unit_active(step):
    """True while mempaper-apt@<step> runs. is-active needs no privileges."""
    try:
        return subprocess.run(
            ['systemctl', 'is-active', '--quiet', f'mempaper-apt@{step}.service'],
            timeout=15).returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def _apt_step_alive(step):
    """Whether mempaper-apt@<step> may still be running.

    Errs towards yes. The runner's PID in /proc is the direct answer. systemctl
    is only a fallback, and only a clear 'inactive' or 'failed' counts as gone:
    while dpkg's systemd trigger reloads or re-executes systemd, is-active fails
    for a moment, and reading that as gone abandoned steps that were still
    running and finished fine.
    """
    pid = _read_text(os.path.join(APT_STATE_DIR, f'{step}.pid'))
    if pid.isdigit() and os.path.exists(f'/proc/{pid}'):
        return True
    try:
        state = subprocess.run(
            ['systemctl', 'is-active', f'mempaper-apt@{step}.service'],
            capture_output=True, text=True, timeout=15).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return True
    return state not in ('inactive', 'failed')


def _read_text(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ''


def _run_apt_direct(step, say):
    """The pre-unit path: sudo the command and stream it. Killable, as before."""
    proc = subprocess.Popen(['sudo'] + APT_STEPS[step], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1,
                            env=_apt_env())
    for line in proc.stdout:
        say(clean_line(line))
    proc.wait()
    return proc.returncode


def run_apt_step(step, say=None):
    """Run one apt step to completion and return its exit code.

    `say(line, header=False)` receives each output line. If the step is already
    running - started by a worker that has since been replaced - this attaches
    to it rather than starting another, and returns that run's result.

    The unit writes its output to /run/mempaper-apt/<step>.log and ends by
    writing exit=N to <step>.status; this follows both. A worker replaced while
    it waits here loses only the view, never the step.
    """
    say = say or (lambda line, header=False: None)
    if not (os.path.exists(APT_RUNNER) and os.path.exists(APT_UNIT_FILE)):
        return _run_apt_direct(step, say)

    unit = f'mempaper-apt@{step}.service'
    if _apt_unit_active(step):
        say(f'{unit} is already running; following it', header=True)
    else:
        # A second of slack for filesystems that store whole-second mtimes.
        started = time.time() - 1
        if not _start_apt_unit(unit):
            return _run_apt_direct(step, say)
        if not _apt_reported_since(step, started):
            say(f'{unit} did not report in; see journalctl -u {unit}', header=True)
            return 1
    return _follow_apt_step(step, unit, say)


def package_list_time():
    """When the package list was last refreshed, as a timestamp, or None.

    apt leaves the list alone if nothing is new, so the traces of a refresh
    count as well: the stamp of Debian's daily job and the last 'update' step
    here. apt-get update also reports success without a network, but then its
    log has 'Err:' lines.
    """
    times = []
    for path in ('/var/lib/apt/lists', '/var/lib/apt/periodic/update-stamp',
                 '/var/lib/apt/periodic/update-success-stamp'):
        with contextlib.suppress(OSError):
            times.append(os.path.getmtime(path))
    log = _read_text(os.path.join(APT_STATE_DIR, 'update.log'))
    if _read_text(_apt_status_path('update')) == 'exit=0' and not re.search(r'^Err:', log, re.MULTILINE):
        with contextlib.suppress(OSError):
            times.append(os.path.getmtime(_apt_status_path('update')))
    return max(times, default=None)


def _start_apt_unit(unit):
    """Start the unit. False most likely on a device whose sudoers predates the grant."""
    try:
        proc = subprocess.run(['sudo', 'systemctl', 'start', unit],
                              capture_output=True, text=True, timeout=60)
    except (subprocess.SubprocessError, OSError) as exc:
        print(f'⚠️ Could not start {unit}: {exc}')
        return False
    if proc.returncode != 0:
        print(f'⚠️ Could not start {unit}: {(proc.stderr or "").strip()}')
    return proc.returncode == 0


def _apt_status_path(step):
    return os.path.join(APT_STATE_DIR, f'{step}.status')


def _apt_reported_since(step, started):
    """Wait for this run's status file, for up to 30 s.

    Otherwise a stale exit=N from the last run of the same step could be
    mistaken for the result of this one.
    """
    deadline = time.time() + 30
    while time.time() < deadline:
        try:
            if os.path.getmtime(_apt_status_path(step)) >= started:
                return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


class _LogFollower:
    """Passes on the lines that are appended to a log file."""

    def __init__(self, path, say):
        self.path = path
        self.say = say
        self.position = 0
        self.partial = ''

    def read(self):
        try:
            with open(self.path, errors='replace') as f:
                f.seek(0, os.SEEK_END)
                if f.tell() < self.position:  # started over
                    self.position, self.partial = 0, ''
                f.seek(self.position)
                chunk = f.read()
                self.position = f.tell()
        except OSError:
            return
        *lines, self.partial = (self.partial + chunk).split('\n')
        for line in lines:
            self.say(clean_line(line))

    def finish(self):
        """Pass on a last line that has no line end."""
        if self.partial:
            self.say(clean_line(self.partial))


def _follow_apt_step(step, unit, say):
    """Report a running step's output until it ends; returns its exit code."""
    log = _LogFollower(os.path.join(APT_STATE_DIR, f'{step}.log'), say)
    last_check, gone_checks = time.time(), 0
    while True:
        # Before the log, so that everything a finished step wrote is read.
        status = _read_text(_apt_status_path(step))
        log.read()
        if status.startswith('exit='):
            log.finish()
            try:
                return int(status.split('=', 1)[1])
            except ValueError:
                return 1
        # The runner writes exit=N from its EXIT trap, so a unit that stopped
        # without one was killed outright. Only concluded after three checks
        # ten seconds apart all find it gone, since giving up on a step that is
        # still running is worse than waiting half a minute longer.
        if time.time() - last_check >= 10:
            last_check = time.time()
            alive = _apt_step_alive(step) or _read_text(_apt_status_path(step)).startswith('exit=')
            gone_checks = 0 if alive else gone_checks + 1
            if gone_checks >= 3:
                log.finish()
                say(f'{unit} stopped without reporting a result', header=True)
                return 1
        time.sleep(1)


# Packages a source-built Pillow links against. Pillow is compiled on this
# device rather than installed as a wheel - that is what the .pillow-rebuild-
# needed mechanism exists for - so when one of these moves underneath it the
# result is a Pillow that either lost a codec or refuses to import. A full
# upgrade is precisely the operation that moves them.
PILLOW_NATIVE_DEPS = (
    'libjpeg62-turbo', 'libwebp7', 'libwebpdemux2', 'libwebpmux3',
    'libfreetype6', 'libopenjp2-7', 'zlib1g', 'libtiff6', 'liblcms2-2',
)

# Held to pin the Python minor the venv is built against. Never a candidate for
# removal, and named here so the guard below can say so by name.
PYTHON_PINS = ('python3', 'python3-dev', 'python3-venv')


def permissions_hint(translations, project_dir):
    """What to run over SSH when root's helper scripts are missing or outdated.

    With an absolute path, as the checkout is in the service user's home rather
    than the admin's, and with the account the grants are for, which cannot run
    this itself.

    A translation missing a placeholder is fine; one with a stray brace is not,
    so formatting failures fall back to the unformatted string rather than
    taking the update down over a message.
    """
    text = (translations or {}).get(
        'helpers_not_updated',
        'Warning: the helper scripts do not match this version. If you want to keep this version, '
        'run over SSH as a user that can use sudo: '
        'cd {path} && sudo bash tools/install_permissions.sh {user}')
    try:
        return text.format(path=project_dir, user=os.environ.get('USER', 'mempaper'))
    except (KeyError, IndexError, ValueError):
        return text


# One action per line: 'Inst name [old] (new archive [arch])' for an upgrade,
# the same without the bracketed old version for a package that was not
# installed before, and 'Remv name [version]' for a removal. A Debian version
# never contains a space, so the first token inside each bracket or parenthesis
# is the whole of it.
_APT_SIM_ACTION = re.compile(
    r'^(?P<verb>Inst|Remv)\s+(?P<name>\S+)'
    r'(?:\s+\[(?P<old>[^\]\s]+)\])?'
    r'(?:\s+\((?P<new>[^\s)]+))?'
)


def simulate_dist_upgrade_detailed(low_priority=False):
    """What a full upgrade would do, without doing any of it.

    `apt-get -s` prints one machine-readable verb per action - Inst, Conf,
    Remv - which is far steadier to parse than the human summary and is the
    reason this can be trusted as a gate. An Inst line carrying a bracketed
    old version is an upgrade; one without is a new package.

    Runs unprivileged on purpose: simulation needs no root, so the preview a
    user is shown before approving costs no grant at all.

    Returns (upgrade, install, remove, error), each package a dict of name and
    the versions it moves between: 'from' is empty for a package that was not
    installed, 'to' is empty for one being removed. The versions are on the same
    lines the verbs are, so reporting them costs nothing beyond keeping them -
    and they are what turns "3 to upgrade" into something a person can check
    against what they believe is installed.

    Any failure yields empty lists and an error string, and the caller must
    treat that as "do not proceed" - an unreadable simulation is not permission
    to run the real thing.

    Every error string returned here reaches a browser - the preview endpoint
    puts it in a JSON response, and the full-upgrade run emits it over the
    socket. So a failure to run the command at all is logged server-side and
    reported generically: the exception text carries interpreter internals and
    filesystem paths, which say more about the host than the person clicking
    "upgrade" needs. apt's own stderr below is kept, being the diagnostic the
    operator actually came for and not a view into the process.
    """
    try:
        proc = subprocess.run(
            [*(('nice', '-n', '19') if low_priority else ()), 'apt-get', '-s', 'dist-upgrade'],
            capture_output=True, text=True, timeout=180
        )
    except (subprocess.SubprocessError, OSError) as exc:
        return [], [], [], safe_error(exc, 'apt-get -s dist-upgrade could not be run')
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or '').strip().splitlines()
        return [], [], [], '; '.join(tail[-3:]) or f'apt-get -s exited {proc.returncode}'

    upgrade, install, remove = [], [], []
    for line in proc.stdout.splitlines():
        match = _APT_SIM_ACTION.match(line)
        if not match:
            continue
        name = match.group('name')
        old, new = match.group('old') or '', match.group('new') or ''
        if match.group('verb') == 'Remv':
            remove.append({'name': name, 'from': old, 'to': ''})
        elif old:
            upgrade.append({'name': name, 'from': old, 'to': new})
        else:
            # No old version to move from: not installed before this run.
            install.append({'name': name, 'from': '', 'to': new})
    return upgrade, install, remove, None


def simulate_dist_upgrade():
    """The same three sets, as bare package names.

    What the gate and the closing verification ask of the simulation is
    membership and counts - is anything protected in the removal list, is
    anything still outstanding - and neither has a version in the question.
    """
    upgrade, install, remove, error = simulate_dist_upgrade_detailed()
    return ([p['name'] for p in upgrade],
            [p['name'] for p in install],
            [p['name'] for p in remove],
            error)


def installed_versions(names):
    """{name: version} for those of `names` dpkg currently has installed."""
    if not names:
        return {}
    try:
        proc = subprocess.run(
            ['dpkg-query', '-W', '-f=${Package} ${Status} ${Version}\\n'] + list(names),
            capture_output=True, text=True, timeout=30
        )
    except (subprocess.SubprocessError, OSError):
        return {}
    out = {}
    for line in (proc.stdout or '').splitlines():
        parts = line.split()
        # 'name want error state version' — only an installed state has a
        # version worth recording, and a purged package prints none at all.
        if len(parts) >= 5 and parts[3] == 'installed':
            out[parts[0]] = parts[4]
    return out


# The update log is a browser element, not a terminal. Helper scripts color
# their output for the SSH case - postinstall.sh sets a blue step marker and a
# green tick - and those escapes arrived in the log as literal [0;34m noise
# wrapped around every line.
_ANSI_RE = re.compile(r'\x1B\[[0-9;]*[A-Za-z]')


def clean_line(line):
    """One line of subprocess output, ready to show in the browser."""
    return _ANSI_RE.sub('', line).rstrip('\n').rstrip()


def line_emitter(emit, event, phase, language):
    """Adapt a route's socket emit into the emit(line, header=False) callback
    the helpers below take, so they stay free of event names and phase labels.
    What the helper scripts print is shown in the user's language.

    'header' is added only when true, keeping the payload byte-identical to the
    ones built inline everywhere else - the page keys off its presence.
    """
    def _say(line, header=False):
        payload = {'line': translate_script_line(line, language), 'phase': phase}
        if header:
            payload['header'] = True
        emit(event, payload)
    return _say


def _apt_env():
    """The environment apt subprocesses should run with.

    There is no terminal behind a web request, so debconf tried Dialog, then
    Readline, then Teletype, and announced each failure before falling back to
    Noninteractive - eight lines of apology in the log on every single run.
    Naming the frontend up front skips the whole cascade.

    Passed as the child's environment rather than on the command line, because
    the sudoers set grants these invocations by exact command match
    ('apt-get update', no wildcard): 'sudo DEBIAN_FRONTEND=noninteractive
    apt-get update' is a *different* command and sudo refuses it outright. It
    reaches root through the env_keep grant install_permissions.sh writes
    instead. A device whose sudoers predates that grant simply drops the
    variable and behaves exactly as it does today.

    This settles the frontend, not dpkg's conffile question - that would need
    -o Dpkg::Options::=--force-confold, which is again a command line the
    grants would no longer match. dpkg with no tty on stdin keeps the installed
    conffile and says so, which is the answer we would have given anyway.
    """
    env = dict(os.environ)
    env['DEBIAN_FRONTEND'] = 'noninteractive'
    return env


def flag_pillow_rebuild(project_dir, before, emit):
    """Set the rebuild flag if any library Pillow links against has moved.

    `before` is a {name: version} snapshot taken before the apt work started.
    Pillow is compiled on this device, so when one of these moves underneath it
    the build in the venv is linked against a version that is no longer
    installed - it loses a codec, or refuses to import at all. Reuses the
    existing .pillow-rebuild-needed mechanism rather than inventing a second.

    A package missing from `before` was newly installed, which is not a move. A
    package missing *now* was removed, which the protected-package gate exists
    to prevent and which rebuilding could not repair in any case.

    Returns the names whose version changed, or [] - including when the flag
    could not be written, since a caller that cannot record the need has
    nothing useful to report about it.
    """
    after = installed_versions(PILLOW_NATIVE_DEPS)
    moved = sorted(n for n, v in after.items() if before.get(n) not in (None, v))
    if not moved:
        return []
    try:
        with open(os.path.join(project_dir, '.pillow-rebuild-needed'), 'w') as f:
            f.write('native libraries changed: ' + ', '.join(moved))
    except OSError:
        return []
    emit('Pillow will be rebuilt from source after restart ('
         + ', '.join(moved) + ' changed)', header=True)
    return moved


ROOT_LIB = '/usr/local/lib/mempaper'
REFRESH_WRAPPER = '/usr/local/bin/mempaper-refresh-permissions'


def root_helpers_stale(project_dir):
    """True when root's copies of the helper files differ from this checkout.

    tools/root_files.txt lists them. Comparing contents rather than releases
    also catches a device that missed an earlier refresh.
    """
    try:
        with open(os.path.join(project_dir, 'tools', 'root_files.txt'), encoding='utf-8') as f:
            paths = [ln.strip() for ln in f if ln.strip() and not ln.startswith('#')]
        for path in paths:
            with open(os.path.join(project_dir, path), 'rb') as ours, \
                 open(os.path.join(ROOT_LIB, path), 'rb') as roots:
                if ours.read() != roots.read():
                    return True
    except OSError:
        return True
    return False


def refresh_root_helpers(project_dir, translations, emit):
    """Bring the sudo wrappers, grants and root-owned scripts to this release.

    Root accepts them only from a signed release tag and refuses to go back to
    an older one (tools/verify_release.py), so this can fail on a fork, an
    untagged checkout or a downgrade. The update goes on with the helpers that
    are installed, and the log says what to run over SSH.

    Skipped when nothing differs: rewriting /etc on every update costs writes
    on devices that keep / read-only. Returns True when the helpers are current.
    """
    if not root_helpers_stale(project_dir):
        return True
    if os.path.exists(REFRESH_WRAPPER):
        emit((translations or {}).get('refreshing_permissions',
                                      'Refreshing helper scripts and sudo permissions...'),
             header=True)
        try:
            subprocess.run(['sudo', 'mount', '-o', 'remount,rw', '/'],
                           timeout=10, capture_output=True)
            proc = subprocess.Popen(['sudo', REFRESH_WRAPPER], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                emit(clean_line(line))
            if proc.wait() == 0:
                return True
        except (subprocess.SubprocessError, OSError) as e:
            emit(f'Warning: {e}')
    emit(permissions_hint(translations, project_dir), header=True)
    return False


def run_postinstall(wrapper, translations, emit):
    """Run the postinstall wrapper, showing its output only if it did something.

    The script reports what it did on a POSTINSTALL_RESULT= line. That line is
    protocol between it and this function, not something to put in front of a
    user, so it is consumed here and never emitted - it leaked into the browser
    log verbatim for as long as one of the two call sites streamed the script
    directly instead of going through this.

    Buffered for the same reason: the script is idempotent and every check
    announces itself even when it changed nothing, so streaming it wrote four
    lines of 'already correct' into the log on every update forever. Its own
    output over SSH is untouched; only the browser view is condensed.

    Returns the exit code, or None if the wrapper could not be run at all.
    """
    t = translations or {}
    try:
        proc = subprocess.Popen(
            ['sudo', wrapper], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1
        )
    except (subprocess.SubprocessError, OSError) as exc:
        emit(f'Warning: {exc}', header=True)
        return None

    buffered = []
    # Assume it did something: an older postinstall.sh emits no marker at all,
    # and showing its output is the safe way to be wrong.
    changed = True
    for line in proc.stdout:
        text = clean_line(line)
        if text.startswith('POSTINSTALL_RESULT='):
            changed = text.split('=', 1)[1].strip() != 'unchanged'
            continue
        buffered.append(text)
    proc.wait()

    if changed or proc.returncode != 0:
        emit(t.get('applying_postinstall',
                   'Applying system settings...'), header=True)
        for text in buffered:
            emit(text)
    else:
        emit(t.get('postinstall_unchanged',
                   'System settings are already correct'), header=True)
    if proc.returncode != 0:
        emit(t.get('postinstall_failed',
                   'Warning: not all system settings could be applied (exit code {code})')
             .format(code=proc.returncode), header=True)
    return proc.returncode


def protected_packages():
    """Packages a full upgrade must never be allowed to remove.

    Everything apt-requirements.txt declares, plus the Python metapackages
    the venv is pinned against. These are the packages whose absence turns
    the device into a brick that can only be fixed with a keyboard and a
    monitor, which is the failure this whole gate exists to prevent.
    """
    entries = parse_apt_requirements(os.path.join(PROJECT_ROOT, 'apt-requirements.txt'))
    return set(package_names(entries)) | set(PYTHON_PINS)
