"""Removes crontab entries of features mempaper no longer has.

A crontab outlives the release that wrote it. An entry whose script is gone
would fail on every run, with nobody reading the log.
"""
import subprocess

# The weekly meme download: the marker on every line mempaper wrote, and the
# scripts that entries typed by hand call.
_MEME_MARKER = '# mempaper-meme-sync'
_MEME_SCRIPTS = ('sync_memes.py', 'download_all_memes.py')


def _is_retired(line):
    """A commented line counts only with the marker; other comments are the user's."""
    if _MEME_MARKER in line:
        return True
    return (not line.lstrip().startswith('#')
            and any(script in line for script in _MEME_SCRIPTS))


def remove_retired_entries():
    """Drop the retired lines from the calling user's crontab.

    Writes only when there is something to remove. Never raises: this runs at
    startup, which a crontab must not stop.
    """
    try:
        current = subprocess.run(['crontab', '-l'], capture_output=True, text=True, timeout=15)
        lines = current.stdout.splitlines() if current.returncode == 0 else []
        kept = [line for line in lines if not _is_retired(line)]
        if len(kept) == len(lines):
            return
        text = '\n'.join(kept).rstrip('\n')
        written = subprocess.run(['crontab', '-'], input=text + '\n' if text else '',
                                 capture_output=True, text=True, timeout=15)
        if written.returncode == 0:
            print(f'Removed {len(lines) - len(kept)} retired line(s) from the crontab')
        else:
            print(f'WARNING: could not update the crontab: {written.stderr.strip()}')
    except (OSError, subprocess.SubprocessError) as e:
        print(f'WARNING: could not check the crontab: {e}')
