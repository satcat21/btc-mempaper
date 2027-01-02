"""Which version pins in apt-requirements.txt the archive still offers.

The Debian and Raspberry Pi archives keep only the current version of each
package. A pin is right on the day it is written and stale the day a security
or point release replaces that version - and nothing on a device says so until
an install trips over it. This reads the same package indexes a device reads,
straight over HTTP, so it runs anywhere: on a laptop, or on a schedule in CI.

    python tools/check_apt_pins.py
    python tools/check_apt_pins.py --suggest      # print the lines to paste
    python tools/check_apt_pins.py --write        # rewrite the stale pins in place

Exits 1 when any pin is stale or its package is not found, 0 when every pin is
still offered, and 2 when an index could not be read at all.

The suite comes from the file's own '# pins-for:' line. The archives default to
the two a 32-bit Raspberry Pi OS device uses, for armhf.
"""

import argparse
import gzip
import lzma
import os
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.apt_requirements import (  # noqa: E402
    parse_apt_requirements, pinned_versions, pins_target,
)

DEFAULT_ARCHIVES = (
    'http://raspbian.raspberrypi.com/raspbian',
    'http://archive.raspberrypi.com/debian',
)
DEFAULT_COMPONENTS = ('main',)
DEFAULT_ARCH = 'armhf'


# ── Debian version ordering ──────────────────────────────────────────────────
# Where two archives offer the same package (hostapd is in both), apt installs
# the higher version, so "current" has to mean what apt would pick. This is
# dpkg's own comparison: epoch, then upstream, then revision, each compared as
# alternating non-digit and digit runs, with '~' sorting before everything,
# even the end of the string.

def _order(c):
    if c == '~':
        return -1
    return ord(c) if c.isalpha() else ord(c) + 256


def _sort_key(part):
    """An upstream version or revision as a list that compares as dpkg orders it.

    Alternates between non-digit runs, as lists of character ranks, and numbers.
    Each run ends in 0, so that only '~' sorts before a run that has ended.
    Nothing counts as 0.
    """
    key = []
    for text, number in re.findall(r'(\D*)(\d*)', part or '0'):
        key += [[*map(_order, text), 0], int(number or 0)]
    return key


def version_key(version):
    """Sorts versions the way dpkg does."""
    epoch, _, rest = version.rpartition(':') if ':' in version else ('0', '', version)
    upstream, _, revision = rest.rpartition('-') if '-' in rest else (rest, '', '0')
    return int(epoch or 0), _sort_key(upstream), _sort_key(revision)


def compare_versions(a, b):
    """-1, 0 or 1, as dpkg --compare-versions orders a against b."""
    ka, kb = version_key(a), version_key(b)
    return (ka > kb) - (ka < kb)


def newest(versions):
    return max(versions, key=version_key)


# ── Package indexes ──────────────────────────────────────────────────────────

def _fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'mempaper-check-apt-pins'})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def read_index(archive, suite, component, arch):
    """{package: {versions}} from one archive's Packages index."""
    base = f'{archive.rstrip("/")}/dists/{suite}/{component}/binary-{arch}/Packages'
    last_err = None
    for suffix, decode in (('.xz', lzma.decompress), ('.gz', gzip.decompress), ('', bytes)):
        try:
            text = decode(_fetch(base + suffix)).decode('utf-8', 'replace')
            break
        except (urllib.error.URLError, OSError, lzma.LZMAError, EOFError) as e:
            last_err = e
    else:
        raise RuntimeError(f'{base}[.xz|.gz]: {last_err}')

    offered = {}
    name = None
    for line in text.splitlines():
        if line.startswith('Package:'):
            name = line.split(':', 1)[1].strip()
        elif line.startswith('Version:') and name:
            offered.setdefault(name, set()).add(line.split(':', 1)[1].strip())
        elif not line.strip():
            name = None
    return offered


def check(pins, offered):
    """[(name, pinned, status, current)], status one of ok / stale / missing."""
    rows = []
    for name, pinned in pins.items():
        versions = offered.get(name)
        if not versions:
            rows.append((name, pinned, 'missing', None))
        elif pinned in versions:
            rows.append((name, pinned, 'ok', newest(versions)))
        else:
            rows.append((name, pinned, 'stale', newest(versions)))
    return rows


def rewrite(path, replacements):
    """Swap 'name=old' for 'name=new' in place, keeping comments and layout."""
    with open(path, encoding='utf-8', newline='') as f:
        text = f.read()
    for name, (old, new) in replacements.items():
        text = re.sub(rf'(?m)^(\s*{re.escape(name)}=){re.escape(old)}(?=\s|$)',
                      lambda m, new=new: m.group(1) + new, text)
        # The header lists pinned packages as examples; keep those in step too.
        text = text.replace(f'{name}={old}', f'{name}={new}')
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def _parse_args():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--file', default=os.path.join(root, 'apt-requirements.txt'))
    ap.add_argument('--suite', help="default: the file's '# pins-for:' line")
    ap.add_argument('--arch', default=DEFAULT_ARCH)
    ap.add_argument('--archive', action='append', help='repeatable; default: the Raspberry Pi OS archives')
    ap.add_argument('--component', action='append', help='repeatable; default: main')
    ap.add_argument('--suggest', action='store_true', help='print replacement lines for stale pins')
    ap.add_argument('--write', action='store_true', help='rewrite stale pins in the file')
    ap.add_argument('--markdown', action='store_true', help='report as a markdown table (for CI issues)')
    return ap.parse_args()


def read_indexes(archives, suite, components, arch):
    """{package: {versions}} over every archive and component."""
    offered = {}
    for archive in archives:
        for component in components:
            for name, versions in read_index(archive, suite, component, arch).items():
                offered.setdefault(name, set()).update(versions)
    return offered


def _print_table(rows):
    width = max(len(name) for name, *_ in rows)
    for name, pinned, status, current in rows:
        note = ''
        if status != 'ok':
            note = f'  -> archive has {current}' if current else '  -> not in archive'
        print(f'{name:<{width}}  {pinned:<32} {status.upper():<7}{note}')


def _print_markdown(rows, target):
    print(f'Pinned packages checked against {target}:\n')
    print('| Package | Pinned | Archive offers | Status |')
    print('|---|---|---|---|')
    for name, pinned, status, current in rows:
        print(f'| {name} | `{pinned}` | `{current or "-"}` | {status} |')


def main():
    args = _parse_args()
    suite = args.suite or pins_target(args.file)
    if not suite:
        print("No '# pins-for:' line in the file and no --suite given.", file=sys.stderr)
        return 2
    pins = pinned_versions(parse_apt_requirements(args.file, apply_pins=True))
    if not pins:
        print('No pinned packages - nothing to check.')
        return 0
    try:
        offered = read_indexes(args.archive or DEFAULT_ARCHIVES, suite,
                               args.component or DEFAULT_COMPONENTS, args.arch)
    except RuntimeError as e:
        print(f'Could not read index: {e}', file=sys.stderr)
        return 2

    rows = check(pins, offered)
    if args.markdown:
        _print_markdown(rows, f'{suite}/{args.arch}')
    else:
        _print_table(rows)

    stale = {name: (pinned, current) for name, pinned, status, current in rows if status == 'stale'}
    if args.suggest and stale:
        print('\nReplacement lines for apt-requirements.txt:')
        for name, (_old, new) in stale.items():
            print(f'{name}={new}')
    if args.write and stale:
        rewrite(args.file, stale)
        print(f'\nRewrote {len(stale)} pin(s) in {args.file}.')

    bad = sum(status != 'ok' for _, _, status, _ in rows)
    if bad:
        print(f'\n{bad} of {len(rows)} pins are not offered by the archive.', file=sys.stderr)
        return 1
    print(f'\nAll {len(rows)} pins are offered by the archive.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
