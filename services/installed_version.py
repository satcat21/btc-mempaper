"""Which release is checked out, answered without starting git.

git resolves a tag to its commit, and on a Pi Zero starting it takes long enough
to notice. Its answer is kept in a file together with the state of the
repository it was given for. Comparing that state takes a few file reads, and a
checkout or a changed tag makes it differ.
"""
from utils.atomic_io import atomic_write_json
from utils.paths import PROJECT_ROOT
import json
import os
import subprocess

GIT_DIR = os.path.join(PROJECT_ROOT, '.git')
CACHE_FILE = os.path.join(PROJECT_ROOT, 'cache', 'installed_version.json')

# The last answer, for devices where the file cannot be written.
_last = None


def _git(*args):
    return subprocess.check_output(['git', *args], cwd=PROJECT_ROOT,
                                   stderr=subprocess.DEVNULL).decode().strip()


def current_tag():
    """The release tag that is checked out, or None between releases."""
    try:
        return _git('describe', '--tags', '--exact-match', 'HEAD')
    except subprocess.CalledProcessError:
        return None


def current_commit(short=False):
    """The commit that is checked out."""
    return _git('rev-parse', *(['--short'] if short else []), 'HEAD')


def _mtime(name):
    try:
        return os.stat(os.path.join(GIT_DIR, name)).st_mtime_ns
    except FileNotFoundError:
        return 0


def _head_commit():
    """The commit HEAD names, read from git's own files."""
    with open(os.path.join(GIT_DIR, 'HEAD')) as f:
        head = f.read().strip()
    if not head.startswith('ref: '):
        return head
    ref = head[len('ref: '):]
    try:
        with open(os.path.join(GIT_DIR, ref)) as f:
            return f.read().strip()
    except FileNotFoundError:
        pass
    with open(os.path.join(GIT_DIR, 'packed-refs')) as f:
        for line in f:
            if line.rstrip().endswith(' ' + ref):
                return line.split()[0]
    return None


def _repository_state():
    """What the version depends on: the commit, and when the tags last changed.

    None when it cannot be read, such as in a linked worktree.
    """
    try:
        commit = _head_commit()
        return [commit, _mtime('refs/tags'), _mtime('packed-refs')] if commit else None
    except OSError:
        return None


def known_version():
    """{'tag', 'commit'} if it is known without asking git, else None."""
    global _last
    state = _repository_state()
    if state is None:
        return None
    if _last is None or _last.get('state') != state:
        try:
            with open(CACHE_FILE, encoding='utf-8') as f:
                _last = json.load(f)
        except (OSError, ValueError):
            return None
        if not isinstance(_last, dict) or _last.get('state') != state:
            _last = None
            return None
    return {'tag': _last.get('tag'), 'commit': _last.get('commit')}


def installed_version():
    """{'tag', 'commit'} of the checkout; tag is None between releases."""
    global _last
    known = known_version()
    if known:
        return known
    # Read before git is asked, so that a checkout in between leaves an entry
    # that matches nothing rather than one that is wrong.
    state = _repository_state()
    version = {'tag': current_tag(), 'commit': current_commit(short=True)}
    if state is not None:
        _last = {'state': state, **version}
        try:
            atomic_write_json(CACHE_FILE, _last)
        except OSError as e:
            print(f"⚠️ Could not store the installed version: {e}")
    return version
