"""The packages waiting for a rebuild, and whether the build unit is working on them.

Two files can hold them: the flag an update or install.sh leaves, and the queue
handed to mempaper-build.service, which keeps what a stopped or interrupted run
did not finish. The unit never starts by itself, so both only wait.
"""
import contextlib
import json
import os
import subprocess

from utils.paths import PROJECT_ROOT
from utils.wheel_platform import MAX_ATTEMPTS, REBUILD_FLAG, format_flag, parse_flag

FLAG_PATH = os.path.join(PROJECT_ROOT, REBUILD_FLAG)
QUEUE_PATH = os.path.join(PROJECT_ROOT, 'cache', 'build-queue.json')
BUILD_UNIT = 'mempaper-build.service'


def pending_rebuilds():
    """[(name, version, attempts)]. The flag is newer, so it wins for a package in both."""
    entries = {}
    for name, version, attempts in _queued() + _flagged():
        entries[name] = (name, version, attempts)
    return list(entries.values())


def save_pending(entries):
    """Make `entries` the whole list of waiting packages."""
    if entries:
        with open(FLAG_PATH, 'w') as fh:
            fh.write(format_flag(entries))
    else:
        _remove(FLAG_PATH)
    _remove(QUEUE_PATH)


def unit_active():
    """Whether the build unit is running. None if systemd cannot be asked."""
    try:
        probe = subprocess.run(['systemctl', 'is-active', BUILD_UNIT],
                               capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return probe.stdout.strip() == 'active'


def _flagged():
    try:
        with open(FLAG_PATH) as fh:
            return parse_flag(fh.read())
    except OSError:
        return []


def _queued():
    try:
        with open(QUEUE_PATH) as fh:
            jobs = json.load(fh).get('jobs', [])
    except (OSError, ValueError):
        return []
    specs = [(job.get('spec', '').partition('=='), job.get('attempts', 0))
             for job in jobs if job.get('kind') == 'rebuild']
    return [(name, version, attempts) for (name, _, version), attempts in specs
            if name and version and attempts < MAX_ATTEMPTS]


def _remove(path):
    with contextlib.suppress(OSError):
        os.remove(path)
