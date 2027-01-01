"""The releases that can be installed from the git remote.
"""
from utils.paths import PROJECT_ROOT
import re
import requests
import subprocess

# The first version that supports updates from the web page. Installing an older
# one would leave the user no way back without SSH.
MIN_VERSION = (2, 0, 0)

# Hosts whose API shape has been established, so the next page load asks the
# right one straight away. Per process and never written down: a host that
# changes software between restarts is not worth the file, and a failure is
# not recorded at all - a server that was down once is asked again.
_RESOLVED_API_KINDS = {}


def _release_api_request(kind, remote_url, remote_host, remote_path, api_token):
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


def _fetch_api_releases(kind, remote_url, remote_host, remote_path, api_token):
    """(kind, releases) from the hosting platform's API.

    An unresolved host ('auto') is asked in turn until one API answers with a
    list. A host that answers none comes back as 'git' with no releases, and the
    tags are then the whole of the list. That is not remembered, so a host that
    was merely unreachable is asked again next time.
    """
    if kind == 'auto':
        kind = _RESOLVED_API_KINDS.get(remote_host, 'auto')
    for candidate in (['gitlab', 'gitea'] if kind == 'auto' else [kind]):
        api_url, headers = _release_api_request(
            candidate, remote_url, remote_host, remote_path, api_token)
        if not api_url:
            continue
        try:
            resp = requests.get(api_url, headers=headers, timeout=15)
            resp.raise_for_status()
            payload = resp.json()
        except (requests.RequestException, ValueError):
            continue
        # A list, specifically: a login page and an error object are both
        # perfectly good JSON and neither is a set of releases.
        if isinstance(payload, list):
            _RESOLVED_API_KINDS[remote_host] = candidate
            return candidate, payload
    return ('git' if kind == 'auto' else kind), []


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
    """Every tag the remote has, or the local ones when it cannot be reached.

    ls-remote rather than fetch: it asks the remote without writing to .git,
    which also works while / is mounted read-only between updates.
    """
    tags = []
    try:
        out = subprocess.run(['git', 'ls-remote', '--tags', '--refs', 'origin'],
                             cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=30)
        if out.returncode == 0:
            tags = [line.split('refs/tags/', 1)[1].strip()
                    for line in out.stdout.splitlines() if 'refs/tags/' in line]
    except (subprocess.SubprocessError, OSError):
        pass
    return tags or subprocess.run(['git', 'tag', '-l'], cwd=PROJECT_ROOT,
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


def available_releases():
    """The installable releases, newest first, and where to read about them.

    A release is an object on the hosting platform, separate from its tag, and a
    self-hosted mirror copies tags but not those objects. So the API's entries,
    which carry the title, date and notes, are completed with every tag they
    leave out: a tag is always installable here.
    """
    from mempaper_app import _git_env, _parse_git_remote, _platform_label, _release_api_kind

    remote_url = _origin_url()
    remote_host, remote_path = _parse_git_remote(remote_url)
    kind, api_releases = _fetch_api_releases(
        _release_api_kind(remote_url, remote_host),
        # GIT_API_TOKEN in .env gives access to a private repository.
        remote_url, remote_host, remote_path, _git_env('GIT_API_TOKEN'))

    # The page links to this. A private mirror is fetched through a URL carrying
    # a read-only token (https://user:token@host/...), which must not end up in
    # an href on the settings page.
    repo_url = re.sub(r'^(https?://)[^@/]+@', r'\1', remote_url)
    # A host that keeps no release objects has no page for them, so there the
    # link goes to the repository.
    releases_page = {'gitlab': '/-/releases', 'github': '/releases', 'gitea': '/releases'}

    releases = [_release_entry(rel, kind) for rel in api_releases
                if rel.get('tag_name') and not _too_old(rel['tag_name'])]
    listed = {r['tag'] for r in releases}
    tags = _remote_tags()
    dates = _local_tag_dates()
    for tag in tags:
        if tag in listed or _too_old(tag):
            continue
        listed.add(tag)
        releases.append({
            'tag': tag,
            'name': tag,
            # A tag only the remote has yet shows without a date.
            'published_at': dates.get(tag, ''),
            'body': '',
            'prerelease': False,
            'draft': False
        })

    # The page marks the first entry as the latest release. Tags that are not a
    # version sort after those that are.
    def newest_first(release):
        version = _parse_version(release['tag'])
        return version is not None, version or ()

    releases.sort(key=newest_first, reverse=True)
    return {'releases': releases, 'repo_url': repo_url,
            'releases_url': repo_url + releases_page.get(kind, ''),
            'platform': _platform_label(kind, remote_url, remote_host)}
