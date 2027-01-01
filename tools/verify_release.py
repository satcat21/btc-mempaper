#!/usr/bin/env python3
"""Install the root-owned helper files of a signed release.

    verify_release.py <project_dir> <service_user>

Run as root by /usr/local/bin/mempaper-refresh-permissions, from the root-owned
copy in /usr/local/lib/mempaper. It lets the web updater, which runs as the
service user, bring the helper scripts up to date without being able to choose
what they contain.

The checkout and its .git belong to the service user, so nothing in them is
believed. Git runs as that user and only hands over raw objects. Root then
checks the chain itself: the release key signed the tag, the tag names a commit
by hash, the commit a tree, the tree the files. Every object is hashed here, so
a file reaches root only if the signature covers it.

Two more rules close the way back to an older release, which is signed as well:
  - the release must contain this mechanism (tools/root_files.txt), because the
    helpers of earlier ones run scripts from the checkout;
  - its version must not be lower than the installed one.

Standard library only, and started with -I: root must not import anything from
the virtualenv or the working directory.
"""

import base64
import hashlib
import os
import pwd
import re
import shutil
import subprocess
import sys
import tempfile

ROOT_LIB = '/usr/local/lib/mempaper'
MANIFEST = 'tools/root_files.txt'
INSTALLER = 'tools/install_permissions.sh'

_MAX_OBJECT = 8 * 1024 * 1024
_TAG_NAME = re.compile(r'v\d{1,6}(\.\d{1,6}){1,3}')
_SHA1 = re.compile(r'[0-9a-f]{40}')
_PATH = re.compile(r'[A-Za-z0-9_@][A-Za-z0-9_@.-]*(/[A-Za-z0-9_@][A-Za-z0-9_@.-]*)*')


class Refused(Exception):
    """The release cannot be trusted, or is not one that may be installed."""


def version_key(tag):
    """v2.9 < v2.10, and v2.9 == v2.9.0."""
    parts = [int(n) for n in tag[1:].split('.')]
    return tuple(parts + [0] * (4 - len(parts)))


class Checkout:
    """Raw git objects, read as the service user and checked by hash."""

    def __init__(self, project_dir, user):
        self.project_dir = project_dir
        self.account = pwd.getpwnam(user)

    def _git(self, *args):
        """Output of a git command, which runs without root.

        The repository's own configuration can make git run programs, so this
        must never be started as root.
        """
        with tempfile.TemporaryFile() as out:
            proc = subprocess.run(
                ['git', '-C', self.project_dir, *args],
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
                user=self.account.pw_uid, group=self.account.pw_gid, extra_groups=[],
                cwd='/', start_new_session=True, timeout=120,
                env={'HOME': self.account.pw_dir, 'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
            if proc.returncode != 0:
                raise Refused(f'git {args[0]} failed in {self.project_dir}')
            if out.tell() > _MAX_OBJECT:
                raise Refused(f'git {args[0]} returned too much data')
            out.seek(0)
            return out.read()

    def release_tags(self):
        """Release tags on the checked-out commit, newest version first."""
        names = self._git('tag', '--points-at', 'HEAD').decode('ascii', 'replace').split()
        return sorted((n for n in names if _TAG_NAME.fullmatch(n)),
                      key=version_key, reverse=True)

    def tag_object(self, name):
        return self._git('cat-file', 'tag', f'refs/tags/{name}')

    def read(self, kind, sha):
        data = self._git('cat-file', kind, sha)
        header = f'{kind} {len(data)}\0'.encode()
        if hashlib.sha1(header + data).hexdigest() != sha:
            raise Refused(f'{kind} {sha[:12]} does not match its hash')
        return data


def binary_keyring(armored):
    """An ASCII-armored public key as the binary keyring gpgv reads."""
    match = re.search(r'-----BEGIN PGP PUBLIC KEY BLOCK-----\r?\n(?:[^\r\n]+\r?\n)*\r?\n'
                      r'([A-Za-z0-9+/=\s]+?)(?:\r?\n=[A-Za-z0-9+/]{4})?\s*'
                      r'-----END PGP PUBLIC KEY BLOCK-----', armored)
    if not match:
        raise Refused('no public key found in the installed pubkey.asc')
    return base64.b64decode(''.join(match.group(1).split()))


def verify_signature(tag, armored_key):
    """The part of a tag object that the release key signed."""
    marker = b'-----BEGIN PGP SIGNATURE-----'
    at = tag.find(b'\n' + marker)
    if at < 0:
        raise Refused('the tag is not signed')
    payload, signature = tag[:at + 1], tag[at + 1:]
    with tempfile.TemporaryDirectory() as tmp:
        paths = {}
        for name, data in (('keyring.gpg', binary_keyring(armored_key)),
                           ('tag.sig', signature), ('tag', payload)):
            paths[name] = os.path.join(tmp, name)
            with open(paths[name], 'wb') as f:
                f.write(data)
        try:
            proc = subprocess.run(
                ['gpgv', '--homedir', tmp, '--status-fd', '1',
                 '--keyring', paths['keyring.gpg'], paths['tag.sig'], paths['tag']],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except FileNotFoundError:
            raise Refused('gpgv is not installed') from None
    if proc.returncode != 0 or b'[GNUPG:] VALIDSIG ' not in proc.stdout:
        raise Refused('the tag is not signed by the installed release key')
    return payload


def signed_commit(payload):
    """(release name, commit hash) out of a verified tag."""
    head = payload.split(b'\n\n', 1)[0].decode('utf-8', 'replace').split('\n')
    fields = dict(line.split(' ', 1) for line in head if ' ' in line)
    name, sha = fields.get('tag', ''), fields.get('object', '')
    if (fields.get('type') != 'commit' or not _SHA1.fullmatch(sha)
            or not _TAG_NAME.fullmatch(name)):
        raise Refused('the tag does not name a release commit')
    return name, sha


class Tree:
    """The files of one commit, by path."""

    def __init__(self, checkout, commit_sha):
        self._checkout = checkout
        self._dirs = {}
        first = checkout.read('commit', commit_sha).split(b'\n', 1)[0].decode('ascii', 'replace')
        self._root = first.partition('tree ')[2]
        if not _SHA1.fullmatch(self._root):
            raise Refused('malformed commit')

    def _entries(self, sha):
        if sha not in self._dirs:
            data, entries, pos = self._checkout.read('tree', sha), {}, 0
            while pos < len(data):
                end = data.index(b'\0', pos)
                mode, _, name = data[pos:end].partition(b' ')
                entries[name.decode('utf-8', 'replace')] = (
                    mode.decode('ascii', 'replace'), data[end + 1:end + 21].hex())
                pos = end + 21
            self._dirs[sha] = entries
        return self._dirs[sha]

    def file(self, path):
        """Contents of a regular file, or None. Symlinks count as absent."""
        *dirs, name = path.split('/')
        sha = self._root
        for part in dirs:
            mode, sha = self._entries(sha).get(part, (None, None))
            if mode != '40000':
                return None
        mode, sha = self._entries(sha).get(name, (None, None))
        return self._checkout.read('blob', sha) if mode in ('100644', '100755') else None


def manifest_paths(text):
    paths = [line.strip() for line in text.splitlines()
             if line.strip() and not line.strip().startswith('#')]
    for path in paths:
        if not _PATH.fullmatch(path):
            raise Refused(f'unusable path in {MANIFEST}: {path!r}')
    return paths


def installed_release():
    try:
        with open(os.path.join(ROOT_LIB, 'release'), encoding='ascii') as f:
            name = f.read().strip()
    except (OSError, ValueError):
        return None
    return name if _TAG_NAME.fullmatch(name) else None


def extract_release(checkout, stage):
    """Write the checked-out release's root files to stage; return its name."""
    with open(os.path.join(ROOT_LIB, 'pubkey.asc'), encoding='ascii') as f:
        key = f.read()
    tags = checkout.release_tags()
    if not tags:
        raise Refused('the checked-out code is not a release')
    # The name that counts is the one inside the signed object. The service
    # user can point any ref name at any tag.
    release, commit = signed_commit(verify_signature(checkout.tag_object(tags[0]), key))

    current = installed_release()
    if current and version_key(release) < version_key(current):
        raise Refused(f'{release} is older than the installed helpers ({current}); '
                      f'keeping the newer ones')

    tree = Tree(checkout, commit)
    manifest = tree.file(MANIFEST)
    if manifest is None:
        raise Refused(f'{release} predates root-owned helpers; keeping the installed ones')
    paths = manifest_paths(manifest.decode('utf-8'))
    if INSTALLER not in paths:
        raise Refused(f'{INSTALLER} is missing from {MANIFEST}')
    for path in paths:
        data = tree.file(path)
        if data is None:
            raise Refused(f'{release} lists {path} but does not contain it')
        target = os.path.join(stage, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(data)
    return release


def main():
    if len(sys.argv) != 3:
        print('usage: verify_release.py <project_dir> <service_user>', file=sys.stderr)
        return 2
    project_dir, user = sys.argv[1:]
    if os.geteuid() != 0:
        print('verify_release.py must run as root', file=sys.stderr)
        return 1
    # mkdtemp creates it for root alone, so nothing can change a file between
    # the check and its use.
    stage = tempfile.mkdtemp(prefix='mempaper-release-')
    try:
        try:
            release = extract_release(Checkout(project_dir, user), stage)
        except (Refused, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
            print(f'❌ Helper scripts not updated: {e}', flush=True)
            return 1
        print(f'✅ {release}: signature verified', flush=True)
        env = dict(os.environ, MEMPAPER_PROJECT_DIR=project_dir, MEMPAPER_RELEASE=release)
        return subprocess.run(['bash', os.path.join(stage, INSTALLER), user],
                              cwd='/', env=env).returncode
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
