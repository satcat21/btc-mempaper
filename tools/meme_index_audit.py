"""Which memes on disk the renderer cannot match, and why.

A meme is only reachable if two things are true: the image is in the memes
directory, and a record for it exists in index.jsonl or _state_memes.jsonl
carrying something to match on. An image without a record is invisible to
holiday and tag selection however good the picture is - it sits on the card and
is never chosen.

That is the normal state of a meme that was uploaded or copied in. Tags set for
it under Meme Management in the web UI make it selectable.

It also reports the opposite drift: one meme sitting in the directory as two
files, a .webp and a .jpg or .png converted from it. The renderer
picks from the directory, so a meme with two files comes up twice as often as
every other one.

    python tools/meme_index_audit.py
    python tools/meme_index_audit.py --list          # every affected filename
    python tools/meme_index_audit.py --list --csv    # to pipe somewhere

Read-only.
"""

import argparse
import json
import os
import sys

# What the renderer treats as matchable text, from lib/render/memes.py. Kept in
# the same order so the two read the same way; a record with a record but none
# of these fields is indexed and still unmatchable.
TEXT_FIELDS = ('description_en', 'description_de', 'ocr_text',
               'meme_template', 'sentiment', 'humor_type')

IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.gif', '.webp')

INDEX_FILES = ('index.jsonl', '_state_memes.jsonl')


def load_sidecar(memes_dir, name):
    """One of the JSON files the app keeps beside the memes, {} if unusable."""
    try:
        with open(os.path.join(memes_dir, name), encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


def load_records(memes_dir):
    """{id: record} from both index files, first occurrence winning."""
    records = {}
    for name in INDEX_FILES:
        path = os.path.join(memes_dir, name)
        if not os.path.exists(path):
            continue
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                mid = entry.get('id', '')
                if mid and mid not in records:
                    records[mid] = entry
    return records


def matchable(record):
    """True when the record carries anything the renderer could match on."""
    if record.get('tags'):
        return True
    return any(record.get(f) for f in TEXT_FIELDS)


def dupe_key(name, renames):
    """The identity a converted copy shares with the file it was made from.

    A converter keeps the name and changes the extension, and some keep the old
    extension as well and write <uuid>.webp.jpg. Case is dropped because a copy
    that has passed through a case-insensitive filesystem can come back spelled
    differently from the file it was made from.
    """
    stem = os.path.splitext(name)[0]
    if stem in renames:
        return renames[stem].lower()
    inner, ext = os.path.splitext(stem)
    if ext.lower() in IMAGE_SUFFIXES:
        stem = inner
    return stem.lower()


def unmatchable_files(files, records, renames, user_tags):
    """(files without a record, files whose record says nothing)."""
    no_record, no_text = [], []
    for name in files:
        stem = os.path.splitext(name)[0]
        # A renamed file is indexed under the id it arrived with, and a
        # converted copy under the name it had before the conversion. Both are
        # what dupe_key resolves, so a .jpg made from a .webp is judged on the
        # record that describes the picture rather than counted as a stray.
        record = records.get(dupe_key(name, renames)) or records.get(stem)
        if user_tags.get(stem):
            continue
        if record is None:
            no_record.append(name)
        elif not matchable(record):
            no_text.append(name)
    return no_record, no_text


def duplicate_groups(files, renames):
    """[(key, filenames)] for every meme that is there as several files.

    The renderer draws whatever is in the directory, so a .jpg converted from a
    .webp that was left in place beside it is a second chance for that one meme
    every time a card is filled.
    """
    groups = {}
    for name in files:
        groups.setdefault(dupe_key(name, renames), []).append(name)
    return sorted((key, sorted(names)) for key, names in groups.items() if len(names) > 1)


def print_csv(no_record, no_text, duplicates):
    for name in no_record:
        print(f'{name},no-record')
    for name in no_text:
        print(f'{name},no-tags')
    for key, names in duplicates:
        for name in names:
            print(f'{name},duplicate-of-{key}')


def _sample(items, show_all, size):
    """The items to print, and the line that says how many were left out."""
    if show_all or len(items) <= size:
        return items, None
    return items[:size], f'  ... and {len(items) - size} more (--list for all)'


def print_unmatchable(no_record, no_text, total, show_all):
    affected = ([(name, 'no record') for name in no_record]
                + [(name, 'no tags or text') for name in no_text])
    print()
    if not affected:
        print('Every meme on disk can be matched.')
        return
    shown, rest = _sample(affected, show_all, 15)
    for name, why in shown:
        print(f'  {name}  -  {why}')
    if rest:
        print(rest)
    print(f'\n{len(affected)} of {total} cannot be matched by the renderer.')
    print('They still appear in the ordinary rotation; only holiday and tag')
    print('matching needs what they lack. Tags can be set in the settings page.')


def _file_size(path):
    try:
        return f'{os.path.getsize(path) / 1024:8.0f} KB'
    except OSError:
        return '           ?'


def print_duplicates(memes_dir, duplicates, show_all):
    print()
    print('Same meme, more than one file:')
    shown, rest = _sample(duplicates, show_all, 10)
    for key, names in shown:
        print(f'  {key}')
        for name in names:
            print(f'    {_file_size(os.path.join(memes_dir, name))}  {name}')
    if rest:
        print(rest)
    extra = sum(len(names) - 1 for _, names in duplicates)
    print()
    print(f'{extra} extra file(s) across {len(duplicates)} meme(s). Each of those')
    print('memes can be drawn more than once, and each extra file is disk the')
    print('card did not need. Where a group holds a .webp, that is usually the')
    print('original and the copy in another format is the one to remove.')


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--memes-dir', default='static/memes')
    parser.add_argument('--list', action='store_true',
                        help='print every affected filename and every '
                             'duplicate group, not just a sample')
    parser.add_argument('--csv', action='store_true',
                        help='filename,problem - one per line, no headings')
    args = parser.parse_args()

    memes_dir = args.memes_dir
    if not os.path.isdir(memes_dir):
        print(f'No such directory: {memes_dir}', file=sys.stderr)
        return 2

    files = sorted(
        f for f in os.listdir(memes_dir)
        if f.lower().endswith(IMAGE_SUFFIXES) and not f.startswith('_')
    )
    # A renamed file is still indexed by the id it arrived with.
    renames = load_sidecar(memes_dir, '_renames.json')
    records = load_records(memes_dir)
    no_record, no_text = unmatchable_files(
        files, records, renames, load_sidecar(memes_dir, '_user_tags.json'))
    duplicates = duplicate_groups(files, renames)
    if args.csv:
        print_csv(no_record, no_text, duplicates)
        return 0

    # Records with no image left. Harmless to the renderer, but a sign the
    # directory and the index have drifted apart.
    keyed = {os.path.splitext(f)[0] for f in files} | {dupe_key(f, renames) for f in files}
    orphans = sum(1 for meme_id in records if meme_id not in keyed)

    print(f'memes directory : {os.path.abspath(memes_dir)}')
    print(f'image files     : {len(files)}')
    print(f'index records   : {len(records)}')
    if renames:
        print(f'renamed files   : {len(renames)}')
    print()
    print(f'  matchable                       {len(files) - len(no_record) - len(no_text)}')
    print(f'  no record                       {len(no_record)}')
    print(f'  record, nothing to match on     {len(no_text)}')
    if duplicates:
        print(f'  same meme, several files        {len(duplicates)} group(s)')
    if orphans:
        print(f'  index entries with no image     {orphans}')

    print_unmatchable(no_record, no_text, len(files), args.list)
    if duplicates:
        print_duplicates(memes_dir, duplicates, args.list)
    return 0


if __name__ == '__main__':
    sys.exit(main())
