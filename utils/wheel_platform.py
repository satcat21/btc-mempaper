"""Installed extension modules built for a newer CPU than this device implements.

A native module compiled for a higher ARM generation than the hardware has
imports, and usually runs, until a code path reaches an instruction the CPU does
not implement; then it raises SIGILL, which kills the interpreter with no
traceback at whatever moment that path first runs.

Packaging metadata cannot settle it, and it is wrong in both directions.
piwheels builds ARM wheels on newer hardware than the name they are published
under, and the WHEEL file inside keeps the build host's tag - so a wheel that
runs perfectly well here can declare a platform it was merely built on, and
comparing tags reports every one of them as broken. The opposite also happens:
since numpy 2.2.6, piwheels has published genuinely ARMv8 code under
linux_armv6l and linux_armv7l filenames, so a wheel named for this platform is
no evidence that it suits it.

The ELF answers what the packaging cannot. Every ARM object carries a
.ARM.attributes section whose Tag_CPU_arch names the architecture the compiler
was targeting, and e_machine names the instruction set. Reading those from the
installed .so files says what the code requires rather than what its packaging
claims.

What comes out is a finding, not a verdict. Tag_CPU_arch is the highest
architecture of any object linked into a module, so one file compiled for ARMv8
raises it for a library whose reached code paths never need ARMv8 - such a
module can run for months without faulting. So this records what it found and
stops there. Rebuilding costs hours on this hardware, while pinning a version
whose published wheel already suits the CPU usually costs nothing, and choosing
between those is not the device's decision to make on its owner's behalf.
"""

import collections
import contextlib
import os
import platform
import signal
import struct
import subprocess
import sysconfig
import threading
from importlib.metadata import distributions

# Written by the updater, read at startup. One "name==version" per line, with an
# optional ";attempts" suffix so a package that cannot build is not retried for
# ever on every boot.
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

REBUILD_FLAG = '.wheel-rebuild-needed'
MAX_ATTEMPTS = 3

# How long a source build may take before it is abandoned.
SOURCE_BUILD_TIMEOUT = 12 * 3600

# A wheel is fetched, not built. Anything slower than this is a network problem,
# and waiting hours for it only delays finding that out.
WHEEL_FETCH_TIMEOUT = 900

# Packages the worker doing the rebuilding is itself running on. pip replaces a
# package by uninstalling it first, so rebuilding one of these pulls the runtime
# out from under the process, which systemd then restarts. Queued last, that
# costs only the package itself instead of everything queued behind it.
DEFER_LAST = frozenset({'gevent', 'greenlet'})


def queue_order(entries):
    """[(name, version, attempts)] with the runtime's own packages last."""
    return sorted(entries, key=lambda e: e[0].lower().replace('_', '-') in DEFER_LAST)


# ELF machine types, and the ARM ABI's Tag_CPU_arch mapped to the architecture
# generation each value names. Only the ordering of the generations matters: a
# module built for a higher one than the CPU implements can reach an instruction
# the hardware does not have. The M-profile values sit above v7 numerically but
# describe microcontrollers, so they are placed by what they actually require.
EM_ARM = 40
EM_AARCH64 = 183
SHT_ARM_ATTRIBUTES = 0x70000003

_CPU_ARCH_LEVEL = {
    0: 4, 1: 4, 2: 4,            # pre-v4, v4, v4T
    3: 5, 4: 5, 5: 5,            # v5T, v5TE, v5TEJ
    6: 6, 7: 6, 8: 6, 9: 6,      # v6, v6KZ, v6T2, v6K
    10: 7,                       # v7
    11: 6, 12: 6, 13: 7,         # v6-M, v6S-M, v7E-M
    14: 8, 15: 8, 16: 8, 17: 8,  # v8-A and later profiles
}

# Attributes whose value is a NUL-terminated string rather than a ULEB128
# integer. Needed even though none of them are read, because the attribute
# stream is a flat sequence and misreading one loses the position of the rest.
_STRING_ATTRS = frozenset({4, 5, 32, 65, 67})

# Extension modules within one distribution are built together, so a handful
# settles it. On a Pi this is the difference between reading a few files and
# reading a few hundred.
_MAX_FILES_PER_DIST = 4


def platform_tag():
    """This interpreter's wheel platform tag, e.g. linux_armv6l."""
    return sysconfig.get_platform().replace('-', '_').replace('.', '_')


def _uleb128(buf, i):
    value = shift = 0
    while i < len(buf):
        byte = buf[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            break
        shift += 7
    return value, i


def _arm_attributes(data, endian):
    """{tag: value} from a .ARM.attributes section, aeabi vendor, file scope."""
    attrs = {}
    if data[:1] != b'A':
        return attrs
    for start, end in _length_prefixed(data, 1, len(data), endian, 0):
        vendor_end = data.find(b'\0', start, end)
        if vendor_end < 0:
            break
        # Other vendors define their own tags, in a layout of their own.
        if data[start:vendor_end] != b'aeabi':
            continue
        # A sub-section starts with its scope: 1 applies to the whole file, 2
        # and 3 to sections and symbols. Its length counts from that byte.
        for inner, sub_end in _length_prefixed(data, vendor_end + 1, end, endian, 1):
            if data[inner - 5] == 1:
                _read_attributes(data, inner, sub_end, attrs)
    return attrs


def _length_prefixed(data, pos, end, endian, lead):
    """(content start, end) of consecutive blocks. Each starts with lead bytes
    and a 32-bit length that covers the block from its first byte."""
    while pos + lead + 4 <= end:
        length, = struct.unpack_from(f'{endian}I', data, pos + lead)
        if length < 5 or pos + length > end:
            return
        yield pos + lead + 4, pos + length
        pos += length


def _read_attributes(data, pos, end, attrs):
    while pos < end:
        tag, pos = _uleb128(data, pos)
        if tag in _STRING_ATTRS:
            stop = data.find(b'\0', pos, end)
            if stop < 0:
                return
            attrs.setdefault(tag, data[pos:stop].decode('latin-1'))
            pos = stop + 1
        else:
            value, pos = _uleb128(data, pos)
            attrs.setdefault(tag, value)


def elf_profile(path):
    """(e_machine, arm generation or None) for an ELF file, None if unreadable.

    The generation is None for anything that is not 32-bit ARM: there is no
    .ARM.attributes section to read, and the machine type alone already settles
    whether the code can run here.
    """
    try:
        with open(path, 'rb') as fh:
            header = fh.read(52)
            if len(header) < 52 or header[:4] != b'\x7fELF':
                return None
            endian = '<' if header[5] == 1 else '>'
            machine, = struct.unpack_from(f'{endian}H', header, 18)
            if header[4] == 2 or machine != EM_ARM:
                return machine, None

            sh_off, = struct.unpack_from(f'{endian}I', header, 32)
            sh_entsize, sh_num = struct.unpack_from(f'{endian}HH', header, 46)
            if not sh_off or not sh_num or sh_entsize < 24:
                return machine, None
            fh.seek(sh_off)
            table = fh.read(sh_entsize * sh_num)
            for index in range(sh_num):
                base = index * sh_entsize
                if base + 24 > len(table):
                    break
                sh_type, = struct.unpack_from(f'{endian}I', table, base + 4)
                if sh_type != SHT_ARM_ATTRIBUTES:
                    continue
                offset, length = struct.unpack_from(f'{endian}II', table, base + 16)
                fh.seek(offset)
                attrs = _arm_attributes(fh.read(length), endian)
                return machine, _CPU_ARCH_LEVEL.get(attrs.get(6))
            return machine, None
    except (OSError, struct.error):
        return None


def cpu_profile():
    """(e_machine, arm generation) this CPU can execute, or (None, None).

    None means the check does not apply: the SIGILL this guards against is an
    ARM story, and on anything else pip's own tag matching is the whole answer.
    """
    machine = platform.machine().lower()
    if machine in ('aarch64', 'arm64'):
        return EM_AARCH64, 8
    if machine.startswith('armv'):
        digits = ''.join(c for c in machine[4:] if c.isdigit())
        return EM_ARM, int(digits) if digits else 6
    return None, None


def _is_orphan(dist):
    """True for a directory pip left behind rather than a package that is installed.

    pip replaces a package by renaming its directory to ~name and writing the
    new one alongside; an install that dies partway leaves the ~name behind.
    importlib.metadata enumerates it like any other distribution, reporting the
    same project twice - and the orphan still holds the modules the rebuild was
    meant to replace, so the package reads as broken for ever however many times
    it is correctly rebuilt.
    """
    try:
        path = getattr(dist, '_path', None)
        if path is None:
            return False
        return any(part.startswith('~') for part in str(path).split(os.sep))
    except Exception:
        return False


def _extension_modules(dist):
    """Absolute paths of the compiled modules a distribution installed."""
    try:
        files = dist.files or []
    except Exception:
        return []
    found = []
    for entry in files:
        name = os.path.basename(str(entry))
        if not (name.endswith('.so') or '.so.' in name):
            continue
        try:
            found.append(str(dist.locate_file(entry)))
        except Exception:
            continue
        if len(found) >= _MAX_FILES_PER_DIST:
            break
    return found


def _incompatibilities(dist, want_machine, want_level):
    """What is wrong with the compiled modules of a distribution for this CPU."""
    reasons = []
    for path in _extension_modules(dist):
        machine, level = elf_profile(path) or (want_machine, None)
        if machine != want_machine:
            reasons.append(f'{os.path.basename(path)}: built for machine '
                           f'{machine}, this CPU is {want_machine}')
        elif level is not None and level > want_level:
            reasons.append(f'{os.path.basename(path)}: built for ARMv{level}, '
                           f'this CPU is ARMv{want_level}')
    return reasons


def _dist_name(dist):
    """The name in its metadata, None if that cannot be read."""
    try:
        return dist.metadata['Name']
    except Exception:
        return None


def incompatible_dists():
    """[(name, version, [reasons])] for packages built for a newer CPU than this.

    What this reports is what the binary declares, not what it will do.
    Tag_CPU_arch is the highest architecture of any object linked into the
    module, so a single file compiled with -march=armv8-a raises it for the
    whole library - and the rest of that library may never reach an ARMv8
    instruction. A package reported here can run for months without faulting;
    what is certain is that it was not built for this device, and that if such
    an instruction is reached the interpreter dies with SIGILL and no traceback.

    Treat it as a finding to act on, not a verdict already delivered. A
    distribution with no compiled modules is never reported, nor is one built
    for this generation or an older one - older ARM code runs correctly on
    newer hardware.
    """
    want_machine, want_level = cpu_profile()
    if want_machine is None:
        return []

    found = []
    for dist in distributions():
        name = None if _is_orphan(dist) else _dist_name(dist)
        reasons = _incompatibilities(dist, want_machine, want_level) if name else []
        if reasons:
            found.append((name, dist.version, reasons))
    return sorted(found)


def parse_flag(text):
    """[(name, version, attempts)] from the flag file, skipping exhausted entries."""
    out = []
    for line in (text or '').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        spec, _, attempts = line.partition(';')
        name, _, version = spec.partition('==')
        if not name or not version:
            continue
        try:
            n = int(attempts) if attempts else 0
        except ValueError:
            n = 0
        if n < MAX_ATTEMPTS:
            out.append((name.strip(), version.strip(), n))
    return out


def format_flag(entries):
    """Flag file body from [(name, version, attempts)]."""
    return ''.join(f'{n}=={v};{a}\n' for n, v, a in entries)


def build_tmpdir():
    """A scratch directory for source builds, on disk rather than in RAM.

    /tmp is tmpfs on Raspberry Pi OS, sized at half of RAM - about 210 MB on a
    512 MB device. Compiling numpy or Cython writes far more object code than
    that, and the assembler then fails with ENOSPC partway through, which reads
    as a compiler error rather than as a filesystem that ran out. The card has
    tens of gigabytes; the build only has to be pointed at it.
    """
    path = os.path.join(PROJECT_DIR, 'cache', 'build-tmp')
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except OSError:
        return None


def build_env():
    """Environment for a pip build: unbuffered output, scratch space on disk."""
    env = dict(os.environ, PYTHONUNBUFFERED='1')
    scratch = build_tmpdir()
    if scratch:
        env['TMPDIR'] = scratch
    return env


def rebuild_argv(pip_path, name, version, source=True):
    """pip command that reinstalls a distribution for this device's platform.

    --no-cache-dir stops pip satisfying the request out of the very wheel it
    just downloaded. `source` picks which way the package is obtained: a
    published wheel for this platform, or a build from source when the index
    carries none.

    The source form names the package rather than passing :all:. :all: applies
    to the whole resolution, so pip also compiles the build backend - ninja,
    Cython, patchelf - from source, none of which is what we are trying to
    replace and all of which have wheels. On a Pi Zero that cost 1h44 before
    numpy's own build had started.
    """
    argv = [pip_path, 'install', '--force-reinstall', '--no-cache-dir']
    argv += ['--no-binary', name] if source else ['--only-binary', ':all:']
    return argv + [f'{name}=={version}']


def _kill_session(proc):
    """Kill a process started with start_new_session and all of its children.

    The compilers pip started hold its output open, so reading it to the end
    would wait for them.
    """
    with contextlib.suppress(OSError):
        if hasattr(os, 'killpg'):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()


def _read_lines(stream, tail, on_line):
    """Pass on every line of output as it arrives, keeping the last ones in tail."""
    for line in filter(None, map(str.rstrip, stream)):
        tail.append(line)
        if on_line:
            with contextlib.suppress(Exception):
                on_line(line)


def rebuild(pip_path, name, version, timeout=5400, on_line=None, source=True,
            on_start=None):
    """Rebuild one distribution from source. Returns (ok, tail).

    `on_start` is given a function that ends the build early.

    Output is streamed to `on_line` as it arrives rather than collected at the
    end, because a build here runs for hours and a caller with nothing to show
    for that time is indistinguishable from one that has hung. Only the tail is
    returned, which is all a failure message needs.

    The timeout is enforced by a watchdog rather than by the read loop: a
    compile can fall silent for a long stretch, so waiting for the next line to
    check the clock would let a stuck build run for ever.
    """
    tail = collections.deque(maxlen=60)
    try:
        proc = subprocess.Popen(rebuild_argv(pip_path, name, version, source),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1, env=build_env(),
                                start_new_session=True)
    except Exception as exc:
        return False, str(exc)

    timed_out = threading.Event()

    def _time_out():
        timed_out.set()
        _kill_session(proc)

    watchdog = threading.Timer(timeout, _time_out)
    watchdog.daemon = True
    watchdog.start()
    if on_start:
        on_start(lambda: _kill_session(proc))
    try:
        _read_lines(proc.stdout, tail, on_line)
        proc.wait()
    except Exception as exc:
        _kill_session(proc)
        return False, str(exc)
    finally:
        watchdog.cancel()
        with contextlib.suppress(Exception):
            proc.stdout.close()

    if timed_out.is_set():
        return False, f'timed out after {timeout}s\n' + '\n'.join(tail)
    return proc.returncode == 0, '\n'.join(tail)


if __name__ == '__main__':
    # Run on the device to see what the check makes of it:
    #   .venv/bin/python -m utils.wheel_platform
    machine, level = cpu_profile()
    print(f'platform tag : {platform_tag()}')
    if machine is None:
        print(f'cpu          : {platform.machine()} - not ARM, check does not apply')
    else:
        print(f'cpu          : {platform.machine()} '
              f'(ELF machine {machine}, ARMv{level})')
    bad = incompatible_dists()
    if not bad:
        print('every compiled module runs on this CPU')
    else:
        for name, version, reasons in bad:
            print(f'{name}=={version}')
            for reason in reasons:
                print(f'    {reason}')
