#!/usr/bin/env python3
"""Meme sync against einundzwanzig-memes.space.

One file, because it is deployed as one thing: the weekly crontab entry names
this path, the "Sync now" button in the web UI runs the same command, and both
now get the whole implementation rather than a stub that delegated to two
untracked modules and failed on machines that did not happen to have them.

It has two halves. The first is a client for the site's API - search, tags and
newest, with Tor support and a shared rate limiter. The second is the downloader
built on it: a full catalogue crawl by tag, an incremental update against
/newest, resumable state, and the index the renderer reads.

Command line, which routes/meme_sync.py depends on:

  --update   Download whatever is missing. Streams progress to stdout, one line
             at a time, and the web UI shows those lines as they arrive. A
             non-zero exit is reported as a failed sync.
  --deep     With --update: enumerate the whole catalogue by tag instead of
             reading /newest, which only ever returns the latest fifty.
  --status   Print exactly one word as the last line of stdout - idle, running,
             paused or done. Anything but "idle" makes the web UI show a sync
             as being in progress.
  --stop     Ask a running sync to stop after the current page, and exit 0.
  --tor      Route everything through the local SOCKS proxy.

Unknown flags are accepted and ignored, so a crontab written by an older or
newer release does not become a weekly failure email.

Output carries emoji and typographic dashes, so main() re-encodes stdout and
stderr with errors="replace" before printing anything. Under cron the locale is
whatever the system defaults to and is often plain ASCII, where the first such
print would otherwise raise UnicodeEncodeError - see
_make_output_encoding_safe().

    .venv/bin/python tools/sync_memes.py --update [--deep] [--tor]
    .venv/bin/python tools/sync_memes.py --status
    .venv/bin/python tools/sync_memes.py --stop
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait as _fut_wait, FIRST_COMPLETED
from pathlib import Path
import argparse
import http.client
import json
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# ===========================================================================
# API client for einundzwanzig-memes.space
# ===========================================================================

BASE_URL = "https://einundzwanzig-memes.space"
API_BASE = f"{BASE_URL}/api/v1"

# ---------------------------------------------------------------------------
# Proxy / Tor support
# ---------------------------------------------------------------------------

_proxy_active = False  # True while requests are routed through SOCKS

# Timeouts, direct and over Tor. A Tor request pays for a three-hop circuit
# before a single byte of HTTP moves, and on a Pi Zero building that circuit
# from cold regularly takes longer than the direct-connection timeout allows.
# Ten seconds was enough to fail the SOCKS5 handshake itself — the negotiation
# read timed out mid-reply, every retry re-paid the same cost, and the run died
# with five identical timeouts before Tor had finished bootstrapping once.
API_TIMEOUT_DIRECT = 10
API_TIMEOUT_TOR = 60
IMAGE_TIMEOUT_DIRECT = 15
IMAGE_TIMEOUT_TOR = 90


# Set by Ctrl+C, SIGTERM or the stop file. Every pause waits on it, so a stop
# does not have to sit out a retry delay.
_stop_event = threading.Event()


def _pause(seconds: float) -> None:
    """Wait, or raise RuntimeError("Stopped") as soon as a stop is asked for."""
    if _stop_event.wait(seconds):
        raise RuntimeError("Stopped")


def _transient_errors() -> tuple:
    """Exception types worth retrying, including the SOCKS ones when present.

    PySocks raises its own errors rather than the socket ones. Most surface
    already wrapped in URLError, because they happen inside urllib's do_open —
    but not all of them do, and an unwrapped ProxyError escaping a retry loop
    ends the whole run over what is usually a circuit that needed another try.
    """
    base = (urllib.error.URLError, TimeoutError,
            http.client.RemoteDisconnected, ConnectionResetError)
    try:
        import socks
        return base + (socks.ProxyError,)
    except ImportError:
        return base


def configure_proxy(host: str = "127.0.0.1", port: int = 9050) -> bool:
    """Route all outgoing requests through a SOCKS5 proxy (e.g. Tor).

    Must be called before any network request is made.
    Requires PySocks:  pip install PySocks

    Returns True when the proxy is configured, False when PySocks is missing.
    Configuring the proxy does not mean Tor can reach anything yet — call
    wait_for_proxy() before the first real request to find that out cheaply.
    """
    global _proxy_active
    try:
        import socks
    except ImportError:
        return False
    socks.set_default_proxy(socks.SOCKS5, host, port)
    socket.socket = socks.socksocket
    _proxy_active = True
    return True


def wait_for_proxy(host: str = "einundzwanzig-memes.space", port: int = 443,
                   deadline: int = 240) -> bool:
    """Block until the proxy can actually open a circuit to *host*, or give up.

    This exists because "the SOCKS port accepts connections" and "Tor can carry
    traffic" are different states, and only the second one is useful. A weekly
    cron run that fires shortly after boot hits the gap between them: tor is
    listening, the connect succeeds, and then the SOCKS5 negotiation stalls
    waiting for a circuit that is still being built.

    Spending that wait here rather than in the API retry loop is what makes it
    survivable. The retry loop re-pays the request timeout on every attempt and
    then fails the run; this probe is one cheap connection, retried against a
    deadline, and it reports what it is waiting for instead of printing the same
    timeout five times.

    Returns True once a circuit is up, False if the deadline passes — the caller
    decides whether that is fatal, because a slow circuit here does not
    guarantee the real request will fail.
    """
    if not _proxy_active:
        return True

    started = time.monotonic()
    attempt = 0
    last_error: BaseException | None = None
    while (remaining := deadline - (time.monotonic() - started)) > 0:
        attempt += 1
        try:
            # socket.socket is already the SOCKS class, so this connection is
            # the same path a real request takes — including circuit building.
            with socket.create_connection((host, port), timeout=30):
                if attempt > 1:
                    waited = int(time.monotonic() - started)
                    print(f"🧅 Tor circuit ready after {waited}s", file=sys.stderr)
                return True
        except Exception as exc:  # noqa: BLE001 - probe reports, never raises
            last_error = exc
            print(f"  [tor] waiting for a circuit ({attempt}) — {exc!s:.60}",
                  file=sys.stderr)
        if _stop_event.wait(min(5, remaining)):
            return False

    print(f"⚠️  Tor did not produce a working circuit within {deadline}s "
          f"(last error: {last_error!s:.80})", file=sys.stderr)
    return False


# ---------------------------------------------------------------------------
# Fallback query list used only when the live /api/v1/templates endpoint
# cannot be reached.  _Crawl fetches the real template list first
# and only falls back to this if the request fails.
# These are verified template names from the API (photo_macro, wojak, etc.)
# plus a handful of broad topic terms.
# ---------------------------------------------------------------------------
BROAD_QUERIES: list[str] = [
    "photo_macro",
    "multi_panel_comic",
    "comparison",
    "wojak",
    "tweet_screenshot",
    "chart_meme",
    "reaction_image",
    "quote_image",
    "product_parody",
    "change_my_mind",
    "distracted_boyfriend",
    "drake",
    "expanding_brain",
    "bitcoin",
    "hodl",
    "inflation",
    "bank",
    "fiat",
    "lightning",
    "mining",
]


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------

# Global rate limiter — enforces a minimum gap between any two requests to the
# site, whichever thread sends them.  Prevents HTTP 429s, and connection-refused
# cascades from concurrent image downloads.
_rate_lock = threading.Lock()
_last_request_time: float = 0.0
_MIN_REQUEST_INTERVAL = 1.5  # base seconds between requests (~0.67 req/s)
_rate_backoff: float = 1.0   # dynamic multiplier; doubles on HTTP 429, recovers on success
_MAX_BACKOFF: float = 8.0    # cap at 8× = one request per 12 s

API_ATTEMPTS = 5
IMAGE_ATTEMPTS = 3


def _wait_for_turn() -> None:
    """Reserve the next free request slot and wait until it comes."""
    global _last_request_time
    with _rate_lock:
        now = time.monotonic()
        _last_request_time = max(now, _last_request_time + _MIN_REQUEST_INTERVAL * _rate_backoff)
        wait = _last_request_time - now
    if wait > 0:
        _pause(wait)


def _slow_down() -> None:
    """Double the gap between requests after an HTTP 429."""
    global _rate_backoff
    with _rate_lock:
        _rate_backoff = min(_rate_backoff * 2, _MAX_BACKOFF)
        interval = _MIN_REQUEST_INTERVAL * _rate_backoff
    print(f"  [429] rate limit — interval→{interval:.2f}s, pausing 60s …", file=sys.stderr)


def _speed_up() -> None:
    """Let the gap shrink back toward normal, a little per answered request."""
    global _rate_backoff
    with _rate_lock:
        _rate_backoff = max(1.0, _rate_backoff * 0.95)


def _fetch(url: str, timeout: int) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "einundzwanzig-memes-python/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _retry_delay(exc: BaseException, attempt: int) -> int:
    """Seconds to wait after a failed API request.

    A DNS failure is usually a network hiccup on the device and gets a long
    pause. Over Tor a timeout usually means the circuit is still being built, so
    back off further rather than hammering a half-open connection.
    """
    if "Name or service not known" in str(exc) or "Errno -3" in str(exc):
        return 30
    if _proxy_active:
        return min(30, 5 * 2 ** attempt)
    return 2 ** attempt


def _request(path: str) -> dict:
    """Fetch JSON from the API, retrying on rate limits and transient errors.

    Raises RuntimeError once the attempts are used up, or on any other HTTP
    error.
    """
    _wait_for_turn()
    url = f"{API_BASE}{path}"
    timeout = API_TIMEOUT_TOR if _proxy_active else API_TIMEOUT_DIRECT
    for attempt in range(API_ATTEMPTS):
        try:
            raw = _fetch(url, timeout)
            _speed_up()
            return json.loads(raw.decode())
        except urllib.error.HTTPError as exc:
            if exc.code != 429:
                raise RuntimeError(f"HTTP {exc.code} fetching {url}") from exc
            _slow_down()
            delay = 60
        except _transient_errors() as exc:
            if attempt == API_ATTEMPTS - 1:
                raise RuntimeError(f"Network error fetching {url}: {exc}") from exc
            delay = _retry_delay(exc, attempt)
            print(f"  [retry {attempt+1}/{API_ATTEMPTS}] {exc!s:.80}  waiting {delay}s…",
                  file=sys.stderr)
        _pause(delay)
    raise RuntimeError(f"Still rate limited after {API_ATTEMPTS} attempts: {url}")


def image_url(meme_id: str) -> str:
    """Return the full-size image URL for a meme ID.

    The /images/medium/ static path always returns 200 externally;
    the /api/v1/images/full/ path returns 404, so we use the static path.
    """
    return f"{BASE_URL}/images/medium/{meme_id}.webp"


def fetch_image_bytes(url: str) -> bytes:
    """Download raw image bytes from *url*, retrying transient errors.

    Image bodies are larger than API responses, so the timeout is longer.
    """
    _wait_for_turn()
    timeout = IMAGE_TIMEOUT_TOR if _proxy_active else IMAGE_TIMEOUT_DIRECT
    for attempt in range(IMAGE_ATTEMPTS):
        try:
            return _fetch(url, timeout)
        except _transient_errors() as exc:
            if attempt == IMAGE_ATTEMPTS - 1:
                raise RuntimeError(f"Download failed for {url}: {exc}") from exc
        _pause((2 if _proxy_active else 1.5) ** attempt)


def get_tags() -> list[dict]:
    """Return all meme tags with their type (topic/crypto).

    Each entry: {"name": "bitcoin", "type": "topic"}
    The API returns all ~5800 tags in one response.
    """
    return _request("/tags").get("tags", [])


# ---------------------------------------------------------------------------
# Catalogue crawl
# ---------------------------------------------------------------------------

class _ResumeState:
    """What a crawl has done so far, kept on disk so the next run continues it.

      _state_tags.txt    completed tag names, one per line
      _state_memes.jsonl metadata of every meme found, one JSON per line

    Both are only ever appended to. With directory=None nothing is read or
    written.
    """

    def __init__(self, directory: Path | None):
        self._tags_file = directory / "_state_tags.txt" if directory else None
        self._memes_file = directory / "_state_memes.jsonl" if directory else None
        self._lock = threading.Lock()

    @staticmethod
    def _lines(path: Path | None):
        if path is None or not path.exists():
            return
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield line.strip()

    def _append(self, path: Path | None, lines: list[str]) -> None:
        if path is None or not lines:
            return
        with self._lock, open(path, "a", encoding="utf-8") as f:
            f.writelines(line + "\n" for line in lines)

    def completed_tags(self) -> set[str]:
        return set(self._lines(self._tags_file))

    def discovered(self) -> dict[str, dict]:
        """Every meme recorded so far, by UUID. Damaged lines are skipped."""
        memes = {}
        for line in self._lines(self._memes_file):
            try:
                meme = json.loads(line)
            except json.JSONDecodeError:
                continue
            if meme.get("id"):
                memes[meme["id"]] = meme
        return memes

    def add_memes(self, memes: list[dict]) -> None:
        self._append(self._memes_file, [json.dumps(m, ensure_ascii=False) for m in memes])

    def finish_tag(self, tag: str) -> None:
        self._append(self._tags_file, [tag])

    def forget_tags(self) -> None:
        """Have the next crawl search every tag again, to find memes added since."""
        if self._tags_file:
            self._tags_file.unlink(missing_ok=True)


class _Crawl:
    """Collects the metadata of the full catalogue, tag by tag.

    Uses the real tag list from /api/v1/tags (~5 800 tags) as semantic search
    queries.  Each tag is a term that memes are actually described/tagged with,
    so querying every tag via /search?q=TAG with cursor pagination covers the
    full catalogue deterministically — unlike /random (server-cached, always
    returns the same 50 memes) or filter_template/filter_tag (capped at 100).

    *memes* maps UUID to the raw API record. It starts with what earlier runs
    recorded and grows while run() works.

    max_zero_pages stops paginating a tag after that many consecutive pages
    without a new meme; 0 reads every page. on_new_meme is called from a worker
    thread for each meme not seen before.
    """

    PAGE_SIZE = 50
    PAGE_ATTEMPTS = 3

    def __init__(self, state: _ResumeState, max_zero_pages: int = 0, on_new_meme=None):
        self.memes = state.discovered()
        self._state = state
        self._max_zero_pages = max_zero_pages
        self._on_new_meme = on_new_meme
        self._lock = threading.Lock()   # protects memes
        self._tag_count = 0

    def run(self, workers: int) -> dict[str, dict]:
        """Search every remaining tag and return all memes found.

        A stop request ends each worker after its current page.
        """
        tags = self._remaining_tags()
        self._tag_count = len(tags)
        print(
            f"  [collect_all_ids] {len(tags)} tags — "
            f"workers={workers}  max_zero_pages={self._max_zero_pages} …"
        )
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(self._search_tag, range(1, len(tags) + 1), tags))
        return self.memes

    def _remaining_tags(self) -> list[str]:
        completed = self._state.completed_tags()
        if completed or self.memes:
            print(
                f"  [resume] {len(completed)} completed tags  "
                f"{len(self.memes)} memes already discovered"
            )
        try:
            names = [t["name"] for t in get_tags() if t.get("name")]
        except Exception as exc:
            print(f"  [warn] could not fetch tag list ({exc}), falling back to BROAD_QUERIES",
                  file=sys.stderr)
            names = BROAD_QUERIES
        if not completed:
            return names
        remaining = [name for name in names if name not in completed]
        print(
            f"  [resume] skipping {len(names) - len(remaining)} completed tags — "
            f"{len(remaining)} remaining"
        )
        return remaining

    def _search_tag(self, number: int, tag: str) -> None:
        cursor: str | None = None
        pages = found = new = zero_streak = 0
        while not _stop_event.is_set():
            data = self._fetch_page(tag, cursor, pages)
            results = data.get("results", [])
            if not results:
                break
            fresh = self._keep_new(results)
            pages += 1
            found += len(results)
            new += len(fresh)
            zero_streak = 0 if fresh else zero_streak + 1
            cursor = data.get("next_cursor")
            if not cursor or 0 < self._max_zero_pages <= zero_streak:
                break

        # Only mark the tag as completed if we weren't stopped mid-scan
        stopped = _stop_event.is_set()
        outcome = f"new={new:3d}  total={len(self.memes):5d}" if new else "new=  0  (no new images)"
        print(f"  tag {number:4d}/{self._tag_count} {tag!r:35s}  "
              f"pages={pages}  images={found:4d}  {outcome}{'  [stopped]' if stopped else ''}")
        if not stopped:
            self._state.finish_tag(tag)

    def _fetch_page(self, tag: str, cursor: str | None, page: int) -> dict:
        """One page of search results, or {} when the tag has to be given up."""
        params = {"q": tag, "limit": str(self.PAGE_SIZE)}
        if cursor:
            params["cursor"] = cursor
        path = "/search?" + urllib.parse.urlencode(params)
        retries = self.PAGE_ATTEMPTS - 1
        for retry in range(1, self.PAGE_ATTEMPTS):
            try:
                return _request(path)
            except RuntimeError as exc:
                print(f"  [warn] tag={tag!r} page={page}: {exc}"
                      f"  — retrying in 60s ({retry}/{retries})", file=sys.stderr)
            if _stop_event.wait(60):
                return {}
        try:
            return _request(path)
        except RuntimeError:
            print(f"  [skip] tag={tag!r}: giving up after repeated failures", file=sys.stderr)
            return {}

    def _keep_new(self, results: list[dict]) -> list[dict]:
        """Record the memes not seen before, and return them."""
        fresh = []
        with self._lock:
            for meme in results:
                if meme["id"] not in self.memes:
                    self.memes[meme["id"]] = meme
                    fresh.append(meme)
        self._state.add_memes(fresh)
        if self._on_new_meme:
            for meme in fresh:
                self._on_new_meme(meme)
        return fresh


# ---------------------------------------------------------------------------
# Incremental check
# ---------------------------------------------------------------------------

def _stored_ids(memes_dir: Path) -> set[str]:
    return {f.stem for f in memes_dir.glob("*.webp") if not f.name.startswith("_")}


def find_new_memes_deep(memes_dir: Path, state: _ResumeState) -> list[dict]:
    """Memes of the whole catalogue that are not yet in *memes_dir*.

    Walks /search?q=TAG over the real tag list, the only enumeration that
    reaches everything. Slow, and the only thing that closes a gap once more
    than fifty memes have appeared between two runs.
    """
    print("  [get_new_meme_ids] deep scan: enumerating every tag, this takes a while")
    catalogue = _Crawl(state).run(workers=4)
    existing = _stored_ids(memes_dir)
    missing = [meme for uid, meme in catalogue.items() if uid not in existing]
    print(
        f"  [get_new_meme_ids] catalogue={len(catalogue)}"
        f"  on_disk={len(existing)}  missing={len(missing)}  (deep scan)"
    )
    return missing


def find_new_memes(memes_dir: Path) -> list[dict]:
    """Memes among the site's newest fifty that are not yet in *memes_dir*.

    Full records, not just UUIDs: the renderer builds its metadata map from
    index.jsonl, so a meme whose image is stored without its record is invisible
    to holiday and tag matching.

    /newest returns the latest 50 and nothing more: its response carries only
    {count, results}, there is no cursor to follow, and count is capped server
    side. That is fine for a daily or weekly check. If more than 50 memes appear
    between two runs, the surplus is invisible here for good, and only
    find_new_memes_deep() reaches it.
    """
    existing = _stored_ids(memes_dir)
    results = _request("/newest?count=50&full=true").get("results", [])
    missing = [meme for meme in results if meme["id"] not in existing]

    # Every one of the newest fifty being new means the window very likely
    # overflowed. Say so, rather than reporting fifty finds as though that were
    # the whole answer.
    if missing and len(missing) == len(results):
        print(
            "  [get_new_meme_ids] every one of the newest "
            f"{len(results)} is new — more have probably been added than this "
            "endpoint can show. Run with --deep to enumerate the catalogue."
        )
    print(f"  [get_new_meme_ids] fetched={len(results)}"
          f"  on_disk={len(existing)}  missing={len(missing)}")
    return missing


# ===========================================================================
# Downloader and command line
# ===========================================================================

_STATUS_FILE = "_state_status.txt"
_STOP_FILE = "_state_stop"

# Set once a bulk run has claimed the status file, so a failure path can release
# it again. None while no run owns it (--status, --stop and --update never do).
_status_out_dir: Path | None = None


# -------------------------------------------------------------------------
# Status helpers
# -------------------------------------------------------------------------

def read_status(out_dir: Path) -> str:
    f = out_dir / _STATUS_FILE
    return f.read_text(encoding="utf-8").strip() if f.exists() else "idle"


def write_status(out_dir: Path, status: str) -> None:
    (out_dir / _STATUS_FILE).write_text(status, encoding="utf-8")


# -------------------------------------------------------------------------
# Downloading
# -------------------------------------------------------------------------

def _make_output_encoding_safe() -> None:
    """Stop a decorative character from being what kills the run.

    This script prints emoji and typographic dashes throughout. Under a UTF-8
    locale that is fine; under cron's, which is whatever the system defaults to
    and is often plain ASCII, the first such print raises UnicodeEncodeError.
    The Tor banner is one of them, so the crash lands immediately after the
    proxy is configured and reads exactly like a Tor failure - a traceback
    through print(), on the line that announces Tor, in a job that was being
    debugged for Tor timeouts.

    Re-encoding the streams fixes every print at once, which rewriting the
    strings one at a time would not: the next contributor to add an emoji would
    reintroduce it. errors="replace" means an undisplayable character degrades
    to a placeholder instead of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            # Redirected to something without reconfigure(); nothing to do, and
            # failing here would defeat the purpose.
            pass


def _image_file(out_dir: Path, uid: str) -> Path:
    return out_dir / f"{uid}.webp"


def _is_stored(out_dir: Path, uid: str) -> bool:
    """A file named after the UUID is enough; the API offers no hash to compare."""
    path = _image_file(out_dir, uid)
    return path.exists() and path.stat().st_size > 0


def _download_one(uid: str, out_dir: Path) -> tuple[str, bool, str]:
    """Download a single meme image. Returns (id, success, error_msg)."""
    if _is_stored(out_dir, uid):
        return uid, True, "skipped"
    try:
        _image_file(out_dir, uid).write_bytes(fetch_image_bytes(image_url(uid)))
        return uid, True, ""
    except RuntimeError as exc:
        return uid, False, str(exc)


class _DownloadQueue:
    """Downloads images in the background while the crawl is still searching."""

    def __init__(self, pool: ThreadPoolExecutor, out_dir: Path):
        self._pool = pool
        self._out_dir = out_dir
        self._futures: list = []
        self._lock = threading.Lock()
        self.success = self.skipped = self.failed = 0

    def add(self, meme: dict) -> None:
        """Queue a meme, unless it is stored already or a stop was asked for."""
        if _stop_event.is_set():
            return
        if _is_stored(self._out_dir, meme["id"]):
            with self._lock:
                self.skipped += 1
            return
        self._futures.append(self._pool.submit(_download_one, meme["id"], self._out_dir))

    def add_missing(self, memes: list[dict]) -> None:
        """Queue what an earlier run found but did not get to download."""
        missing = [meme for meme in memes if not _is_stored(self._out_dir, meme["id"])]
        for meme in missing:
            self.add(meme)
        if missing:
            print(f"  Re-queued {len(missing)} previously discovered memes not yet on disk.")

    def drain(self) -> None:
        """Wait for the queued downloads. A stop cancels those not yet started."""
        total = len(self._futures)
        if total:
            print(f"Waiting for {total} download task(s) to finish …\n")
        finished = 0
        remaining = set(self._futures)
        while remaining and not _stop_event.is_set():
            done, remaining = _fut_wait(remaining, timeout=1.0, return_when=FIRST_COMPLETED)
            for future in done:
                self._count(*future.result())
                finished += 1
                if finished % 200 == 0 or finished == total:
                    print(f"  {finished:>5}/{total}  "
                          f"✓ {self.success}  skip {self.skipped}  ✗ {self.failed}")
        for future in remaining:
            future.cancel()

    def _count(self, uid: str, ok: bool, message: str) -> None:
        if not ok:
            self.failed += 1
            print(f"  [FAIL] {uid}: {message}")
        elif message == "skipped":
            self.skipped += 1
        else:
            self.success += 1


# -------------------------------------------------------------------------
# Index file (JSONL)
# -------------------------------------------------------------------------

def _index_line(meme: dict) -> str:
    record = {**meme, "image_url": image_url(meme["id"])}
    return json.dumps(record, ensure_ascii=False) + "\n"


def append_index(memes: list[dict], index_path: Path) -> int:
    """Add records to index.jsonl without disturbing what is already there.

    write_index() below rewrites the file from a full catalogue, which is right
    after a complete crawl and wrong after an incremental one - it would drop
    every meme this run did not look at. Appending is what an update needs.

    Records already present are skipped, so re-running after a partial failure
    does not duplicate lines.
    """
    known: set[str] = set()
    if index_path.exists():
        with open(index_path, encoding="utf-8") as f:
            for line in f:
                try:
                    known.add(json.loads(line)["id"])
                except Exception:
                    continue

    added = 0
    with open(index_path, "a", encoding="utf-8") as f:
        for meme in memes:
            if meme["id"] in known:
                continue
            f.write(_index_line(meme))
            added += 1
    return added


def write_index(memes: dict[str, dict], index_path: Path) -> None:
    """Write all meme metadata as newline-delimited JSON."""
    with open(index_path, "w", encoding="utf-8") as f:
        for meme in memes.values():
            f.write(_index_line(meme))
    print(f"Index written → {index_path}  ({len(memes)} entries)")


# -------------------------------------------------------------------------
# Commands
# -------------------------------------------------------------------------

_RULE = "=" * 60


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bulk-download all memes from einundzwanzig-memes.space"
    )
    parser.add_argument(
        "--out-dir", default="static/memes", help="Output directory (default: static/memes)"
    )
    parser.add_argument(
        "--workers", type=int, default=1,
        help="Concurrent download threads (default: 1)"
    )
    parser.add_argument(
        "--search-workers", type=int, default=2,
        help="Parallel tag-search workers (default: 2)"
    )
    parser.add_argument(
        "--max-zero-pages", type=int, default=0,
        help="Stop paginating a tag after N consecutive pages with 0 new memes "
             "(default: 0 = disabled, full coverage)"
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Collect UUIDs and write index only — do not download images")
    parser.add_argument("--no-cache", action="store_true",
                        help="Disable resume cache — re-scan all tags from scratch")
    parser.add_argument("--deep", action="store_true",
                        help="with --update: enumerate the whole catalogue by tag "
                             "instead of reading /newest, which only ever returns "
                             "the latest 50. Slow, and the only way to find memes "
                             "older than those.")
    parser.add_argument("--update", action="store_true",
                        help="Fast mode: check /newest for memes not yet on disk")
    parser.add_argument("--status", action="store_true",
                        help="Print current download status (idle/running/paused/done) and exit")
    parser.add_argument("--stop", action="store_true",
                        help="Signal a running download to pause cleanly and exit")
    parser.add_argument("--tor", action="store_true",
                        help="Route all downloads through Tor via SOCKS5 (127.0.0.1:9050). "
                             "Requires Tor running and PySocks installed: pip install PySocks")
    # parse_known_args, not parse_args: a crontab written by another release
    # may pass a flag this version does not know, and rejecting it would turn
    # into a weekly failure email for an argument nobody needs.
    return parser.parse_known_args()[0]


def _use_tor(sends_requests: bool) -> None:
    """Route everything through Tor, or exit when PySocks is missing."""
    if not configure_proxy():
        print("❌  PySocks not installed — cannot enable Tor proxy.")
        print("    Install with:  pip install PySocks")
        sys.exit(1)
    print("🧅 Tor proxy active — all requests route through socks5://127.0.0.1:9050")
    # Wait here rather than discovering it in the first API call. A weekly cron
    # run can fire while tor is still bootstrapping, and the retry loop cannot
    # tell "circuit not built yet" from "host is down": it re-pays the request
    # timeout five times and ends the run.
    # Not fatal on failure — a circuit that is merely slow to appear often
    # carries the request fine a moment later, and the retry loop is still there
    # to catch the case where it does not.
    if sends_requests and not wait_for_proxy():
        print("⚠️  Continuing anyway — the request retries may still succeed.")


def _run_update(out_dir: Path, deep: bool) -> None:
    """Download the memes that are on the site but not on disk."""
    print(f"\n{_RULE}")
    print("Update mode — checking for new memes …"
          + (" (deep scan — whole catalogue by tag)" if deep else ""))
    print(_RULE)
    if deep:
        state = _ResumeState(out_dir)
        new_memes = find_new_memes_deep(out_dir, state)
    else:
        new_memes = find_new_memes(out_dir)
    if new_memes:
        _download_new(new_memes, out_dir)
    else:
        print("No new memes found. Already up to date.")
    if deep:
        # Only now, so a deep scan that is interrupted continues where it was.
        state.forget_tags()


def _download_new(memes: list[dict], out_dir: Path) -> None:
    print(f"\nDownloading {len(memes)} new meme(s) …")
    downloaded = []
    for meme in memes:
        uid, ok, message = _download_one(meme["id"], out_dir)
        if ok:
            downloaded.append(meme)
            print(f"  ✓ {uid}")
        else:
            print(f"  ✗ {uid}: {message}")

    # The image alone is not enough. The renderer matches memes to holidays and
    # tags out of index.jsonl, so one that arrives without its record can never
    # be chosen - it is on the card and invisible to the display. Recorded only
    # for images that actually downloaded, so a failed fetch does not leave a
    # promise the directory cannot keep.
    if downloaded:
        added = append_index(downloaded, out_dir / "index.jsonl")
        print(f"Indexed {added} new meme(s) → {out_dir}/index.jsonl")

    print(f"\nDone.  Downloaded: {len(downloaded)}  Failed: {len(memes) - len(downloaded)}")


def _stop_on_signals() -> None:
    def _on_signal(_signum, _frame):
        print("\n  Interrupt — stopping after current page …", flush=True)
        _stop_event.set()

    signal.signal(signal.SIGINT, _on_signal)
    try:
        signal.signal(signal.SIGTERM, _on_signal)
    except (OSError, ValueError):
        pass  # SIGTERM not available on all platforms (e.g. Windows)


def _watch_stop_file(stop_file: Path) -> None:
    """Turn the file that --stop creates into a stop request."""
    while not _stop_event.is_set():
        if stop_file.exists():
            print("\n  [stop] Stop file detected — pausing …", flush=True)
            _stop_event.set()
        _stop_event.wait(1.0)


def _claim_status(out_dir: Path) -> None:
    """Mark a run as in progress, and remember where.

    The status file outlives the process, and the web UI reads it to decide
    whether a sync is in progress. _fail_network() uses the remembered directory
    to clear "running" when the run ends in an error.
    """
    global _status_out_dir
    _status_out_dir = out_dir
    write_status(out_dir, "running")


def _run_bulk(args: argparse.Namespace, out_dir: Path) -> None:
    """Crawl the whole catalogue and download every image not on disk."""
    _stop_on_signals()
    stop_file = out_dir / _STOP_FILE
    stop_file.unlink(missing_ok=True)   # clear any leftover from a previous run
    watcher = threading.Thread(target=_watch_stop_file, args=(stop_file,), daemon=True)
    watcher.start()
    _claim_status(out_dir)

    print(f"\n{_RULE}")
    print("Bulk download — discovery + download run in parallel")
    if not args.no_cache:
        print(f"  Cache        : {out_dir}/_state_tags.txt  +  _state_memes.jsonl")
    print(f"  Search workers: {args.search_workers}   Download workers: {args.workers}")
    print(f"{_RULE}\n")

    state = _ResumeState(None if args.no_cache else out_dir)
    index_path = out_dir / "index.jsonl"
    if args.dry_run:
        memes = _Crawl(state, args.max_zero_pages).run(args.search_workers)
        stopped = _stop_event.is_set()
        print(f"\nDiscovered {len(memes)} unique memes.")
        write_index(memes, index_path)
        print("\n[dry-run] Skipping image downloads.")
    else:
        memes, queue, stopped = _crawl_and_download(args, out_dir, state)
        write_index(memes, index_path)

    # Lets the watcher end before its file is removed.
    _stop_event.set()
    watcher.join(timeout=2)
    stop_file.unlink(missing_ok=True)

    if not args.dry_run:
        _print_summary(queue, stopped, index_path)
    if not stopped:
        # The next run searches all tags again for newly added memes. Known
        # memes stay recorded, so they are not downloaded twice.
        state.forget_tags()
    write_status(out_dir, "paused" if stopped else "done")


def _crawl_and_download(args: argparse.Namespace, out_dir: Path,
                        state: _ResumeState) -> tuple[dict, _DownloadQueue, bool]:
    """Returns the memes, the finished queue and whether the crawl was stopped."""
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        queue = _DownloadQueue(pool, out_dir)
        crawl = _Crawl(state, args.max_zero_pages, on_new_meme=queue.add)
        queue.add_missing(list(crawl.memes.values()))
        memes = crawl.run(args.search_workers)

        # Taken before the downloads are awaited: a stop during those does not
        # make the crawl itself incomplete.
        stopped = _stop_event.is_set()
        print(f"\nDiscovery {'stopped' if stopped else 'done'} — "
              f"{len(memes)} unique memes total.")
        queue.drain()
    return memes, queue, stopped


def _print_summary(queue: _DownloadQueue, stopped: bool, index_path: Path) -> None:
    print(f"\n{_RULE}")
    print(f"{'Paused' if stopped else 'Done'}.")
    print(f"  Downloaded : {queue.success}")
    print(f"  Skipped    : {queue.skipped}  (already on disk)")
    print(f"  Failed     : {queue.failed}")
    print(f"  Index      : {index_path}")
    print(f"  Images     : {index_path.parent.resolve()}/")
    if stopped:
        print("\n  Progress saved. Run again to resume.")
    print(f"{_RULE}\n")


def main() -> None:
    # Before anything prints, including argparse's own error output.
    _make_output_encoding_safe()
    args = _parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.tor:
        # Asking for the status or a stop sends no request.
        _use_tor(sends_requests=not (args.status or args.stop))

    if args.status:
        print(read_status(out_dir))
    elif args.stop:
        (out_dir / _STOP_FILE).touch()
        print("Stop signal sent. The running download will pause after the current page.")
    elif args.update:
        _run_update(out_dir, args.deep)
    else:
        _run_bulk(args, out_dir)


def _fail_network(exc: BaseException) -> None:
    """Report an unreachable API in a form worth finding in a weekly cron log.

    The API client raises RuntimeError once it has exhausted its retries. A
    traceback would bury the one line that says what is wrong under sixty lines
    of socks.py, http/client.py and urllib.

    Deliberately plain ASCII. This is the path that runs when things are already
    broken, and an emoji here raises UnicodeEncodeError under a non-UTF-8 cron
    locale - making the error reporter the second thing to fail.
    """
    print()
    print("ERROR: could not reach einundzwanzig-memes.space.")
    print(f"   {exc}")
    print()
    if _proxy_active:
        print("   Requests were routed through Tor (socks5://127.0.0.1:9050).")
        print("   This run already waits for a circuit before its first request,")
        print("   so reaching this point usually means tor is not running at all")
        print("   rather than merely slow to bootstrap. Check, in this order:")
        print("     systemctl status tor")
        print("     ss -ltn | grep 9050")
        print("     journalctl -u tor --since -1h")
    else:
        print("   Check the device's internet connection and DNS resolution.")
        print("   If this device is meant to download over Tor, the --tor flag")
        print("   was not passed - the web UI setting is 'Route via Tor'.")
    print()
    print("   Nothing was downloaded. Progress is saved where applicable, and")
    print("   the next scheduled run resumes rather than starting over.")

    # Release the status file. "paused" rather than "idle" because the run is
    # resumable and its discovered-UUID cache survives - there is work
    # outstanding, and saying so is what a later --status is asked to report.
    if _status_out_dir is not None:
        try:
            write_status(_status_out_dir, "paused")
        except OSError as e:
            print(f"   (could not update the status file: {e})")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted.")
        sys.exit(130)
    except RuntimeError as exc:
        # "Stopped" is the cooperative stop path (the GUI button or the stop
        # sentinel file), not a failure - the downloader is resumable and has
        # already written its state, so this is a successful early exit.
        if str(exc) == "Stopped":
            print("\nStopped. The next run resumes where this one left off.")
            sys.exit(0)
        _fail_network(exc)
        sys.exit(2)