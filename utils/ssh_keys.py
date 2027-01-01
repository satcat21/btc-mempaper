"""The block of authorized_keys that holds the SSH keys added in the web settings.

Lines outside the block belong to the operator and are never changed.
"""

import os
import subprocess

BLOCK_START = '# BEGIN mempaper-managed'
BLOCK_END = '# END mempaper-managed'
PI_KEYS_PATH = '/home/pi/.ssh/authorized_keys'


def own_keys_path():
    """The authorized_keys file of the user running this process."""
    return os.path.join(os.path.expanduser('~'), '.ssh', 'authorized_keys')


def with_managed_keys(content, keys=()):
    """The content with the block replaced by one holding keys, or without one."""
    kept = []
    in_block = False
    for line in content.splitlines(keepends=True):
        marker = line.strip()
        if marker in (BLOCK_START, BLOCK_END):
            in_block = marker == BLOCK_START
        elif not in_block:
            kept.append(line)
    result = ''.join(kept).rstrip('\n')
    if result:
        result += '\n'
    if keys:
        block = '\n'.join([BLOCK_START, *keys, BLOCK_END])
        result += ('\n' if result else '') + block + '\n'
    return result


def clear_managed_keys(path):
    """Remove the block from a file of this user. False if there was none."""
    if not os.path.exists(path):
        return False
    with open(path, encoding='utf-8') as f:
        content = f.read()
    if BLOCK_START not in content:
        return False
    with open(path, 'w', encoding='utf-8') as f:
        f.write(with_managed_keys(content))
    return True


def clear_managed_keys_as_root(path, sudo=('sudo',)):
    """The same for a file of another user. Raises OSError if it cannot be written."""
    read = subprocess.run([*sudo, 'cat', path], capture_output=True, text=True, timeout=10)
    if read.returncode != 0 or BLOCK_START not in read.stdout:
        return False
    write = subprocess.run([*sudo, 'tee', path], input=with_managed_keys(read.stdout),
                           capture_output=True, text=True, timeout=10)
    if write.returncode != 0:
        raise OSError((write.stderr or write.stdout).strip())
    return True
