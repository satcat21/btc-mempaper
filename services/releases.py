"""The releases that can be installed from the git remote.
"""
from concurrent.futures import ThreadPoolExecutor
from utils.atomic_io import atomic_write_json
from utils.paths import PROJECT_ROOT
import json
import os
import re
import requests
import subprocess
import time

# The result of the last check, which the page shows while a new one runs. The
# file's age is the age of the check.
CACHE_FILE = os.path.join(PROJECT_ROOT, 'cache', 'releases.json')
MAX_AGE_SECONDS = 3600

# The first version that supports updates from the web page. Installing an older
# one would leave the user no way back without SSH.
MIN_VERSION = (2, 0, 0)


def _parse_git_remote(remote_url):
    """Split a git remote into (host, owner/repo), or (None, None) if unparsable.

    Handles both https://host/owner/repo and the scp-like git@host:owner/repo
    form, which urlparse does not understand. Callers must compare the host
    rather than test for a substring: the update check decides from this whether
    to send an API token to GitHub or to a self-hosted GitLab, and a plain
    'github.com' in url test also matches hosts like github.com.example.org.

    nostr:// is listed with the other schemes so that the npub or nip05 after
    it lands in the host position instead of the scheme being read as one.
    What comes back is an identity rather than a hostname, which is all that
    is wanted of it: it is not github.com, and nothing here asks more.

    A colon separates the host from the path in the scp-like form and from the
    port everywhere else, so an all-digit run after it is read as a port and
    dropped - otherwise a self-hosted instance on :3000, which is where Gitea
    serves by default, hands back a path beginning with its own port number.
    """
    m = re.match(r'^(?:(?:https?|ssh|git|nostr)://)?(?:[^@/]+@)?([^/:]+)(?::\d+)?[:/](.+?)/?$',
                 (remote_url or '').strip())
    return (m.group(1).lower(), m.group(2)) if m else (None, None)


# The release APIs this knows how to read, beside the tags every git remote
# has. 'git' is a remote with no release objects at all - a GRASP or ngit
# server, a nostr remote, a bare mirror - where the tag is the whole of what a
# release is.
RELEASE_API_KINDS = ('github', 'gitlab', 'gitea', 'git')


def _git_env(key):
    """A value from the environment, else from the project's .env file.

    These keys are written into .env by hand on a device with no shell session
    to export them from, so the file is the usual source and the environment
    is the override.
    """
    value = os.getenv(key)
    if value:
        return value
    try:
        from dotenv import dotenv_values
        return dotenv_values(os.path.join(PROJECT_ROOT, '.env')).get(key)
    except Exception:
        return None


def _release_api_kind(remote_url, remote_host):
    """A name from RELEASE_API_KINDS for this remote, or 'auto' to go and ask.

    Only two things can be told from a URL. github.com is itself, and nostr://
    names a protocol with no release objects in it. Everything else is someone
    else's server - a self-hosted GitLab, a Gitea or Forgejo instance, a GRASP
    server, a plain mirror - and a hostname says nothing about which. Those
    resolve by request rather than by guess, which costs one round trip the
    first time a host is seen.

    GIT_API_KIND in .env names the kind outright. Worth setting on a device
    pointed at a host that has no release API, where it saves the asking, and
    on one pointed at a host run by somebody else, where it keeps a configured
    token from being offered to them.
    """
    kind = (_git_env('GIT_API_KIND') or '').strip().lower()
    if kind in RELEASE_API_KINDS:
        return kind
    if (remote_url or '').strip().lower().startswith('nostr://'):
        return 'git'
    if remote_host in ('github.com', 'www.github.com'):
        return 'github'
    return 'auto'


def _platform_label(kind, remote_url, remote_host):
    """What to call this remote on the settings page."""
    named = {'github': 'GitHub', 'gitlab': 'GitLab', 'gitea': 'Gitea'}
    if kind in named:
        return named[kind]
    if (remote_url or '').strip().lower().startswith('nostr://'):
        return 'nostr'
    # The host itself, which says more than a word for "some git server" would.
    return remote_host or 'git'


# Hosts whose API shape has been established, so the next page load asks the
# right one straight away. Per process and never written down: a host that
# changes software between restarts is not worth the file, and a failure is
# not recorded at all - a server that was down once is asked again.
_RESOLVED_API_KINDS = {}


def _release_api_request(kind, remote_url, remote_path, api_token):
    """(url, headers) to ask `kind` for its release list, or (None, {}).

    Gitea and Forgejo copy GitHub's API deliberately, down to the field names
    in each release, so only the path and the way the token is presented
    differ - and the entries they return need no translation below.
    """
    from urllib.parse import urlparse

    if kind == 'github':
        headers = {'Accept': 'application/vnd.github.v3+json'}
        if api_token:
            headers['Authorization'] = f'Bearer {api_token}'
        return f'https://api.github.com/repos/{remote_path}/releases', headers

    parsed = urlparse(remote_url)
    if not parsed.scheme or not parsed.hostname:
        # An scp-style remote (git@host:owner/repo) carries no scheme to build
        # an API URL from, and guessing one would be guessing at the TLS too.
        return None, {}
    base = f'{parsed.scheme}://{parsed.hostname}'
    if parsed.port:
        base += f':{parsed.port}'
    project_path = parsed.path.lstrip('/')

    if kind == 'gitlab':
        headers = {'PRIVATE-TOKEN': api_token} if api_token else {}
        quoted = requests.utils.quote(project_path, safe='')
        return f'{base}/api/v4/projects/{quoted}/releases', headers

    if kind == 'gitea':
        # 'token <value>' rather than a bearer: the form Gitea and Forgejo
        # have accepted throughout, where Bearer is newer than some instances.
        headers = {'Authorization': f'token {api_token}'} if api_token else {}
        return f'{base}/api/v1/repos/{project_path}/releases', headers

    return None, {}


def _parse_version(tag):
    """Parse 'v1.7.0' into a (1, 7, 0) tuple, or None on failure."""
    try:
        return tuple(int(x) for x in tag.lstrip('v').split('.'))
    except (ValueError, AttributeError):
        return None


def _too_old(tag):
    version = _parse_version(tag)
    return version is not None and version < MIN_VERSION


def _origin_url():
    """The remote's URL without a trailing '.git' or slash."""
    url = subprocess.check_output(['git', 'remote', 'get-url', 'origin'],
                                  cwd=PROJECT_ROOT, text=True).strip()
    return url.removesuffix('.git').rstrip('/')


def _ask_release_api(url, headers, etag):
    """(releases, etag) from one API. The releases are None if it still has what
    the ETag stands for. Raises if the answer is not a list of releases."""
    if etag:
        headers = {**headers, 'If-None-Match': etag}
    resp = requests.get(url, headers=headers, timeout=15)
    if resp.status_code == 304:
        return None, etag
    resp.raise_for_status()
    payload = resp.json()
    # A login page and an error object can both be perfectly good JSON.
    if not isinstance(payload, list):
        raise ValueError('not a list of releases')
    return payload, resp.headers.get('ETag')


def _fetch_api_releases(kind, remote_url, remote_host, remote_path, api_token, cached):
    """(kind, entries, etag) from the hosting platform's API.

    An unresolved host ('auto') is asked in turn until one API answers with a
    list. Entries is None when none does; the kind is then 'git' for an
    unresolved host. That is not remembered, so a host that was merely
    unreachable is asked again next time.
    """
    if kind == 'auto':
        kind = _RESOLVED_API_KINDS.get(remote_host, 'auto')
    for candidate in (['gitlab', 'gitea'] if kind == 'auto' else [kind]):
        api_url, headers = _release_api_request(
            candidate, remote_url, remote_path, api_token)
        if not api_url:
            continue
        known_etag = cached['etag'] if cached and cached['kind'] == candidate else None
        try:
            releases, etag = _ask_release_api(api_url, headers, known_etag)
        except (requests.RequestException, ValueError):
            continue
        _RESOLVED_API_KINDS[remote_host] = candidate
        if releases is None:
            return candidate, _cached_entries(cached), etag
        entries = [_release_entry(rel, candidate) for rel in releases
                   if rel.get('tag_name') and not _too_old(rel['tag_name'])]
        return candidate, entries, etag
    return ('git' if kind == 'auto' else kind), None, None


def _release_entry(rel, kind):
    """One API release in the form the page shows.

    GitLab names its fields differently; Gitea's match GitHub's.
    """
    gitlab = kind == 'gitlab'
    tag = rel.get('tag_name', '')
    return {
        'tag': tag,
        'name': rel.get('name', '') or tag,
        'published_at': rel.get('released_at' if gitlab else 'published_at', ''),
        'body': rel.get('description' if gitlab else 'body', ''),
        'prerelease': rel.get('upcoming_release' if gitlab else 'prerelease', False),
        'draft': False if gitlab else rel.get('draft', False)
    }


def _remote_tags():
    """Every tag the remote has, or None when it cannot be reached.

    ls-remote rather than fetch: it asks the remote without writing to .git,
    which also works while / is mounted read-only between updates.
    """
    try:
        out = subprocess.run(['git', 'ls-remote', '--tags', '--refs', 'origin'],
                             cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30)
    except (subprocess.SubprocessError, OSError):
        return None
    if out.returncode != 0:
        return None
    return [line.split('refs/tags/', 1)[1].strip()
            for line in out.stdout.splitlines() if 'refs/tags/' in line]


def _local_tags():
    return subprocess.run(['git', 'tag', '-l'], cwd=PROJECT_ROOT,
                          capture_output=True, text=True).stdout.split()


def _local_tag_dates():
    """{tag: date of its commit} for the tags already here.

    One git call for all of them: a process start per tag adds up to seconds on
    a Pi Zero. %(*authordate) is the commit behind an annotated tag and is empty
    for a lightweight one, where %(authordate) is the commit's own - so exactly
    one of the two is ever set.
    """
    dates = {}
    try:
        out = subprocess.run(
            ['git', 'for-each-ref',
             '--format=%(refname:strip=2)%09%(*authordate:iso-strict)%(authordate:iso-strict)',
             'refs/tags'],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30)
        for line in out.stdout.splitlines():
            name, _, date = line.partition('\t')
            dates[name] = date.strip()
    except (subprocess.SubprocessError, OSError):
        pass
    return dates


def _newest_first(release):
    """Sort key. Tags that are not a version sort after those that are."""
    version = _parse_version(release['tag'])
    return version is not None, version or ()


def _remote_state():
    """Changes when the remote is pointed elsewhere; saves asking git for it."""
    try:
        return os.stat(os.path.join(PROJECT_ROOT, '.git', 'config')).st_mtime_ns
    except OSError:
        return None


def _read_cache():
    """The stored check, if it was made against the current remote."""
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            cached = json.load(f)
        return cached if cached['remote_state'] == _remote_state() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _cached_entries(cached):
    """The cached releases that came from the API rather than from a bare tag."""
    from_api = set(cached['api_tags'])
    return [r for r in cached['result']['releases'] if r['tag'] in from_api]


def _store(cached, fresh):
    """Keep a check for the next page load, writing only what changed."""
    try:
        if fresh == cached:
            os.utime(CACHE_FILE)
        else:
            atomic_write_json(CACHE_FILE, fresh, ensure_ascii=False)
    except OSError as e:
        print(f"⚠️ Could not store the release list: {e}")


def _is_stale():
    try:
        age = time.time() - os.stat(CACHE_FILE).st_mtime
    except OSError:
        return True
    # A device without a clock battery can have a file dated ahead of it.
    return not 0 <= age < MAX_AGE_SECONDS


def available_releases(refresh=False):
    """The installable releases, newest first, and where to read about them.

    Without `refresh` this is the result of the last check, if there is one.
    'stale' then says that it is time for another. 'offline' says that a check
    did not reach the remote, so the list is the last one known.
    """
    cached = _read_cache()
    if cached and not refresh:
        return {**cached['result'], 'stale': _is_stale(), 'offline': False}
    return {**_check_remote(cached), 'stale': False}


# Where a host lists its releases. One that keeps no release objects has no such
# page, so there the link goes to the repository.
_RELEASES_PAGES = {'gitlab': '/-/releases', 'github': '/releases', 'gitea': '/releases'}


def _bare_tag_entries(tags, cached):
    """Entries for tags without a release. The local dates are only looked up if
    the last check did not already have them all."""
    dates = {r['tag']: r['published_at'] for r in cached['result']['releases']} if cached else {}
    if not all(dates.get(tag) for tag in tags):
        dates = _local_tag_dates()
    return [{
        'tag': tag,
        'name': tag,
        # A tag only the remote has yet shows without a date.
        'published_at': dates.get(tag, ''),
        'body': '',
        'prerelease': False,
        'draft': False
    } for tag in tags]


def _check_remote(cached):
    """Ask the remote for its releases and tags, and store what it says.

    A release is an object on the hosting platform, separate from its tag, and a
    self-hosted mirror copies tags but not those objects. So the API's entries,
    which carry the title, date and notes, are completed with every tag they
    leave out: a tag is always installable here.
    """
    remote_url = _origin_url()
    remote_host, remote_path = _parse_git_remote(remote_url)
    # Both are mostly waiting for the network, so they wait together.
    with ThreadPoolExecutor(max_workers=1) as pool:
        tags_answer = pool.submit(_remote_tags)
        kind, entries, etag = _fetch_api_releases(
            _release_api_kind(remote_url, remote_host),
            # GIT_API_TOKEN in .env gives access to a private repository.
            remote_url, remote_host, remote_path, _git_env('GIT_API_TOKEN'), cached)
        tags = tags_answer.result()

    offline = entries is None and tags is None
    if offline and cached:
        return {**cached['result'], 'offline': True}
    # An API that should have answered and did not leaves the titles and notes
    # from the last check, and the result is not kept as a complete one.
    complete = entries is not None or kind == 'git'
    if entries is None and cached and cached['api_tags']:
        kind, entries, complete = cached['kind'], _cached_entries(cached), False

    # The page links to this. A private mirror is fetched through a URL carrying
    # a read-only token (https://user:token@host/...), which must not end up in
    # an href on the settings page.
    repo_url = re.sub(r'^(https?://)[^@/]+@', r'\1', remote_url)
    releases = list(entries or [])
    api_tags = {r['tag'] for r in releases}
    releases += _bare_tag_entries([tag for tag in dict.fromkeys(tags or _local_tags())
                                   if tag not in api_tags and not _too_old(tag)], cached)
    # The page marks the first entry as the latest release.
    releases.sort(key=_newest_first, reverse=True)

    result = {'releases': releases, 'repo_url': repo_url,
              'releases_url': repo_url + _RELEASES_PAGES.get(kind, ''),
              'platform': _platform_label(kind, remote_url, remote_host)}
    if complete and tags is not None:
        _store(cached, {'remote_state': _remote_state(), 'kind': kind, 'etag': etag,
                        'api_tags': sorted(api_tags), 'result': result})
    return {**result, 'offline': offline}
