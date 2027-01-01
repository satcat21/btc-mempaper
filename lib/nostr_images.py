"""Live posts from Nostr accounts the operator follows: fetching, the pool of
the last hour's posts, and picking the next one for the panel.

Nothing a post brings is written to the SD card. Images are held in memory,
downscaled; the card the panel shows is rendered to a RAM disk when there is
one. Only profile names and avatars are kept on disk, in cache/nostr/, and
written only when a profile changes.

Only signed events are trusted. A relay can hand back anything, and what it
hands back ends up on a wall display, so every event an image is taken from
has its id and its BIP-340 signature checked against the author's key.
"""

from PIL import Image
from PIL import ImageOps
from concurrent.futures import ThreadPoolExecutor
from utils.atomic_io import atomic_write_json
import contextlib
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import threading
import time
import uuid
from urllib.parse import urlparse


NOSTR_DIR = os.path.join('cache', 'nostr')
AVATAR_DIR = os.path.join(NOSTR_DIR, 'avatars')
_STATE_PATH = os.path.join(NOSTR_DIR, 'profiles.json')
# Where the rendered card goes: RAM on a Pi, so a card a block does not wear
# the SD card. A desktop without /dev/shm falls back to cache/.
CARD_DIR = (os.path.join('/dev/shm', 'mempaper-nostr') if os.path.isdir('/dev/shm')
            else os.path.join('cache', 'nostr_cards'))
# How long a rendered card stays. Counting files instead removed cards still
# in use: the next block's image is chosen ahead of time and may wait through
# a long block, while other picks write newer cards. Posts leave the pool
# after an hour, so three is ample, and the cards are in RAM, a few MB at most.
_CARD_MAX_AGE = 3 * 3600
_PREVIEW_CACHE_SECONDS = 600
# Where an earlier version kept every image on disk. Removed once.
_LEGACY_DIR = os.path.join('static', 'nostr')
_LEGACY_SHOWN = os.path.join('cache', 'nostr_shown.json')

DEFAULT_RELAYS = [
    'wss://relay.damus.io',
    'wss://nos.lol',
    'wss://relay.primal.net',
    'wss://relay.snort.social',
    'wss://nostr.mom',
]

# Relays that collect profiles, follow lists and relay lists from everywhere.
# Asked for those only, never for posts: an account that publishes to its own
# relays alone is still found by name, and its relay list says where its
# posts are.
INDEXER_RELAYS = [
    'wss://purplepag.es',
    'wss://user.kindpag.es',
    'wss://indexer.coracle.social',
]
# Relays added for posts beyond the configured ones: those most of the
# followed accounts write to (NIP-65), so a post published only there is
# still seen. Capped, because a list of hundreds names hundreds of relays.
_MAX_OUTBOX_RELAYS = 8
# Further attempts, each through another Tor exit, for a relay that refuses
# or drops the connection.
_EXIT_RETRIES = 2

# Outbox relays that serve paying members only and refuse every read with
# HTTP 403, with or without Tor. A followed account naming one in its relay
# list would otherwise take an outbox slot that never yields a post. A
# configured relay is used regardless: that is the operator's choice.
_PAID_RELAY_HOSTS = ('nostr.wine',)
# An outbox relay that refuses the handshake (401/403) is left out this long,
# so its slot goes to the next relay the followed accounts write to.
_OUTBOX_REFUSED_PAUSE = 6 * 3600
# One that fails this many times in a row for any other reason, this long.
_OUTBOX_MAX_FAILURES = 3
_OUTBOX_FAILING_PAUSE = 3600
_outbox_lock = threading.Lock()
_outbox_health = {}     # relay -> {'failures': int, 'until': monotonic time}


def _is_paid_relay(url):
    host = (urlparse(url).hostname or '').lower()
    return any(host == h or host.endswith('.' + h) for h in _PAID_RELAY_HOSTS)


def _outbox_usable(url):
    if _is_paid_relay(url):
        return False
    with _outbox_lock:
        return _outbox_health.get(url, {}).get('until', 0) <= time.monotonic()


def note_outbox_result(url, err=None):
    """Record how an outbox relay did. Returns the pause in seconds when it is
    now being left out, else 0."""
    with _outbox_lock:
        if err is None:
            _outbox_health.pop(url, None)
            return 0
        state = _outbox_health.setdefault(url, {'failures': 0, 'until': 0})
        state['failures'] += 1
        status = (err.get('params') or {}).get('status')
        if status in (401, 403):
            pause = _OUTBOX_REFUSED_PAUSE
        elif state['failures'] >= _OUTBOX_MAX_FAILURES:
            pause = _OUTBOX_FAILING_PAUSE
        else:
            return 0
        state['failures'] = 0
        state['until'] = time.monotonic() + pause
        return pause


def pick_outbox_relays(by_relay, limit):
    """The relays most of the accounts in by_relay ({relay: [pubkey]}) write
    to, up to limit, leaving out paid relays and ones currently failing."""
    usable = [r for r in by_relay if _outbox_usable(r)]
    return sorted(usable, key=lambda r: -len(by_relay[r]))[:limit]
# An account without a name found is looked up again after this long by the
# background lookup, and after _TYPED_RETRY when its npub is typed in. Over Tor
# a lookup fails often enough that an hour of waiting read as "broken".
_NO_PROFILE_RETRY = 10 * 60
_TYPED_RETRY = 2 * 60
# Accounts per background lookup round, and avatars fetched with it.
_LOOKUP_BATCH = 300
_LOOKUP_AVATARS = 30
# A profile looked up this recently survives the clean-up of accounts not in
# the saved list: it is most likely one being added right now.
_KEEP_UNSAVED_PROFILE = 24 * 3600

# Often enough that a post reaches the panel while it is still news; a relay
# query asking only for what is new since the last one is cheap.
FETCH_INTERVAL_SECONDS = 5 * 60
_PROFILE_REFRESH_SECONDS = 30 * 60

# Text notes and NIP-68 picture posts.
_IMAGE_KINDS = [1, 20]

DAY = 24 * 3600
# A post is in the pool for this long after it was published: the operator's
# nostr_pool_minutes, held within these bounds.
POOL_WINDOW = 3600
POOL_WINDOW_MIN = 10 * 60
POOL_WINDOW_MAX = 7 * DAY


def max_per_account(config):
    """Posts per account kept in the pool; 0 means no limit."""
    try:
        value = int(config.get('nostr_max_per_account', DEFAULT_MAX_PER_ACCOUNT))
    except (TypeError, ValueError):
        value = DEFAULT_MAX_PER_ACCOUNT
    return max(0, min(20, value))


def is_sensitive(event):
    """True for a post its author marked as sensitive: a NIP-36 content
    warning, a content-warning label, or a hashtag such as #nsfw."""
    for tag in event.get('tags', []):
        if not isinstance(tag, list) or not tag:
            continue
        if tag[0] == 'content-warning':
            return True
        if tag[0] == 'L' and len(tag) > 1 and tag[1] == 'content-warning':
            return True
        if tag[0] == 't' and len(tag) > 1 and str(tag[1]).lower() in _SENSITIVE_HASHTAGS:
            return True
    return False


def pool_window(config):
    """The pool window in seconds, from the config."""
    try:
        minutes = int(config.get('nostr_pool_minutes', POOL_WINDOW // 60))
    except (TypeError, ValueError):
        minutes = POOL_WINDOW // 60
    return max(POOL_WINDOW_MIN, min(POOL_WINDOW_MAX, minutes * 60))
# A post comes back only after this many other images have been shown.
_MIN_GAP = 2
_MAX_POOL = 40
# Images are downloaded only when a post is about to be shown or previewed:
# a post itself is a few KB of text and links. This many of the posts next in
# line are fetched ahead, so a pick seldom waits on the network.
_PREFETCH = 2
# Download rounds a post gets before it is dropped as unreachable.
_IMAGE_ATTEMPTS = 3
# Posts per account in the pool unless configured: following hundreds of
# accounts, one busy one would otherwise fill it.
DEFAULT_MAX_PER_ACCOUNT = 3
# Hashtags treated like a content warning (NIP-36) when sensitive posts are
# skipped.
_SENSITIVE_HASHTAGS = {'nsfw', 'nsfl', 'porn', 'nude', 'nudity', 'gore'}
_EVENT_LIMIT = 200
# Authors per relay filter. A followed list imported from a contact list can
# run to hundreds, and relays cap how many keys one filter may carry.
_AUTHORS_PER_FILTER = 100
# Avatars fetched per run beyond the ones a card needs right now, so an
# imported list of hundreds fills in over a few runs instead of in one burst.
_AVATARS_PER_RUN = 10
# Posts that have left the pool stay this long, at most this many, newest
# kept. Shown only when memes are off and the pool has nothing that may be
# shown: rotating through the day's posts beats repeating the last one. The
# newest of them is also the settings page's preview when the pool is empty.
_ARCHIVE_WINDOW = DAY
_MAX_ARCHIVE = 30
# While the archive holds fewer than this, a fetch also loads up to
# _ARCHIVE_FILL older posts of the last day, so there is something to rotate
# through from the start.
_ARCHIVE_MIN = 6
_ARCHIVE_FILL = 8

_MAX_DOWNLOAD_BYTES = 15 * 1024 * 1024
# The byte limit says nothing about the decoded size: a few hundred KB of PNG
# can hold 150 megapixels, which is 600 MB in memory on a device with 512 MB.
# At 4 bytes a pixel this is at most 96 MB.
_MAX_PIXELS = 24_000_000
# A baseline JPEG is decoded straight to a fraction of its size (see
# _open_downscaled), so a full-resolution phone photo is fine.
_MAX_PIXELS_JPEG = 50_000_000
# What people post. Pillow reads dozens of formats, and every decoder left out
# is one that a stranger's file cannot reach.
_IMAGE_FORMATS = ('JPEG', 'PNG', 'GIF', 'WEBP', 'AVIF')
# Smaller than this is an emoji, an avatar or a badge, not a picture.
_MIN_SIDE = 200
# Held in memory at this size: the card's image area is 912 px wide, so
# 1000 covers it in either orientation, and lets a JPEG decode at 1/4 scale.
_MAX_HELD_SIDE = 1000

# Perceptual match: 256-bit difference hash. Nostr clients and media hosts
# re-encode on upload, so a repost is rarely byte-identical. 256 bits rather
# than the usual 64 because memes share templates: at 9x8 two captions on the
# same picture hash alike, at 17x16 the lettering still shows.
_DHASH_SIZE = 16
_DHASH_MAX_DISTANCE = 12
_ASPECT_TOLERANCE = 0.05
# Repost check reaches back this far.
_DUPLICATE_MEMORY = DAY

_IMAGE_EXTENSIONS = ('.png', '.jpg', '.jpeg', '.gif', '.webp')
_URL_RE = re.compile(r'https?://[^\s<>"\'\]\)]+', re.IGNORECASE)


# ----------------------------------------------------------------------
# Keys: bech32 (NIP-19)
# ----------------------------------------------------------------------

_BECH32_CHARSET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l'


def _bech32_polymod(values):
    gen = (0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1ffffff) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if ((top >> i) & 1) else 0
    return chk


def _bech32_hrp_expand(hrp):
    return [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]


def _convertbits(data, frombits, tobits, pad=True):
    acc = bits = 0
    out = []
    maxv = (1 << tobits) - 1
    for value in data:
        if value < 0 or value >> frombits:
            return None
        acc = (acc << frombits) | value
        bits += frombits
        while bits >= tobits:
            bits -= tobits
            out.append((acc >> bits) & maxv)
    if pad:
        if bits:
            out.append((acc << (tobits - bits)) & maxv)
    elif bits >= frombits or ((acc << (tobits - bits)) & maxv):
        return None
    return out


def bech32_decode(text):
    """(hrp, bytes) for a bech32 string, or (None, None) when it is not one."""
    text = text.strip()
    if text.lower() != text and text.upper() != text:
        return None, None
    text = text.lower()
    pos = text.rfind('1')
    if pos < 1 or pos + 7 > len(text):
        return None, None
    hrp = text[:pos]
    try:
        data = [_BECH32_CHARSET.index(c) for c in text[pos + 1:]]
    except ValueError:
        return None, None
    if _bech32_polymod(_bech32_hrp_expand(hrp) + data) != 1:
        return None, None
    decoded = _convertbits(data[:-6], 5, 8, pad=False)
    if decoded is None:
        return None, None
    return hrp, bytes(decoded)


def bech32_encode(hrp, payload):
    data = _convertbits(payload, 8, 5)
    values = _bech32_hrp_expand(hrp) + data
    polymod = _bech32_polymod(values + [0] * 6) ^ 1
    checksum = [(polymod >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + '1' + ''.join(_BECH32_CHARSET[d] for d in data + checksum)


def parse_pubkey(text):
    """Hex public key for an npub, an nprofile or 64 hex characters; else None."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if text.startswith('nostr:'):
        text = text[6:]
    if re.fullmatch(r'[0-9a-fA-F]{64}', text):
        return text.lower()
    hrp, payload = bech32_decode(text)
    if hrp == 'npub' and payload and len(payload) == 32:
        return payload.hex()
    if hrp == 'nprofile' and payload:
        # TLV: type 0 is the key itself.
        i = 0
        while i + 2 <= len(payload):
            t, length = payload[i], payload[i + 1]
            value = payload[i + 2:i + 2 + length]
            if t == 0 and len(value) == 32:
                return value.hex()
            i += 2 + length
    return None


def npub(pubkey_hex):
    return bech32_encode('npub', bytes.fromhex(pubkey_hex))


def note_id(event_id_hex):
    return bech32_encode('note', bytes.fromhex(event_id_hex))


_PUBKEY_HEX = re.compile(r'[0-9a-f]{64}')


def avatar_file(pubkey):
    """Where pubkey's avatar is stored, or None for anything but a hex key.

    The key reaches this from requests and from relay data, so the path is
    checked here rather than trusted to every caller: it must be 64 hex
    characters, and the joined path must resolve to a file directly inside
    AVATAR_DIR.
    """
    if not isinstance(pubkey, str) or not _PUBKEY_HEX.fullmatch(pubkey):
        return None
    root = os.path.realpath(AVATAR_DIR)
    path = os.path.realpath(os.path.join(root, pubkey + '.jpg'))
    if not path.startswith(root + os.sep):
        return None
    return path


def configured_accounts(config):
    """[(pubkey_hex, label)] from the config, invalid and repeated keys dropped."""
    out = []
    seen = set()
    for entry in config.get('nostr_accounts', []) or []:
        if not isinstance(entry, dict):
            continue
        pk = parse_pubkey(entry.get('npub', ''))
        if pk and pk not in seen:
            seen.add(pk)
            out.append((pk, str(entry.get('comment', '')).strip()))
    return out


def image_only_accounts(config):
    """Pubkeys whose posts are shown as the bare image, like a meme, instead
    of as a post card: accounts that post pictures without much to read."""
    return {pk for pk, entry in ((parse_pubkey(e.get('npub', '')), e)
                                 for e in config.get('nostr_accounts', []) or []
                                 if isinstance(e, dict))
            if pk and entry.get('image_only') is True}


def configured_relays(config):
    relays = [r.strip() for r in (config.get('nostr_relays') or [])
              if isinstance(r, str) and r.strip().lower().startswith(('wss://', 'ws://'))]
    return relays or list(DEFAULT_RELAYS)


# ----------------------------------------------------------------------
# Event verification: NIP-01 id, BIP-340 Schnorr signature
# ----------------------------------------------------------------------

_P = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
_G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
      0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8, 1)


# Jacobian coordinates: one inversion per scalar multiplication instead of one
# per step. A Pi Zero verifies a signature in well under a second this way.
def _jac_double(pt):
    if pt is None:
        return None
    x, y, z = pt
    if y == 0:
        return None
    ysq = y * y % _P
    s = 4 * x * ysq % _P
    m = 3 * x * x % _P
    nx = (m * m - 2 * s) % _P
    ny = (m * (s - nx) - 8 * ysq * ysq) % _P
    nz = 2 * y * z % _P
    return nx, ny, nz


def _jac_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    z1sq, z2sq = z1 * z1 % _P, z2 * z2 % _P
    u1, u2 = x1 * z2sq % _P, x2 * z1sq % _P
    s1, s2 = y1 * z2sq * z2 % _P, y2 * z1sq * z1 % _P
    if u1 == u2:
        return _jac_double(p1) if s1 == s2 else None
    h, r = (u2 - u1) % _P, (s2 - s1) % _P
    h2 = h * h % _P
    h3 = h * h2 % _P
    u1h2 = u1 * h2 % _P
    nx = (r * r - h3 - 2 * u1h2) % _P
    ny = (r * (u1h2 - nx) - s1 * h3) % _P
    nz = h * z1 * z2 % _P
    return nx, ny, nz


def _jac_mul(pt, k):
    result = None
    addend = pt
    while k:
        if k & 1:
            result = _jac_add(result, addend)
        addend = _jac_double(addend)
        k >>= 1
    return result


def _lift_x(x):
    if x >= _P:
        return None
    c = (pow(x, 3, _P) + 7) % _P
    y = pow(c, (_P + 1) // 4, _P)
    if y * y % _P != c:
        return None
    return x, (y if y % 2 == 0 else _P - y), 1


def _tagged_hash(tag, msg):
    th = hashlib.sha256(tag.encode()).digest()
    return hashlib.sha256(th + th + msg).digest()


def schnorr_verify(msg, pubkey, sig):
    """BIP-340 verification. All three arguments are bytes."""
    if len(msg) != 32 or len(pubkey) != 32 or len(sig) != 64:
        return False
    pt = _lift_x(int.from_bytes(pubkey, 'big'))
    r = int.from_bytes(sig[:32], 'big')
    s = int.from_bytes(sig[32:], 'big')
    if pt is None or r >= _P or s >= _N:
        return False
    e = int.from_bytes(_tagged_hash('BIP0340/challenge', sig[:32] + pubkey + msg), 'big') % _N
    big_r = _jac_add(_jac_mul(_G, s), _jac_mul(pt, _N - e))
    if big_r is None:
        return False
    x, y, z = big_r
    zinv = pow(z, -1, _P)
    zinv2 = zinv * zinv % _P
    ax, ay = x * zinv2 % _P, y * zinv2 * zinv % _P
    return ay % 2 == 0 and ax == r


def verify_event(event):
    """True when the event's id matches its content and its signature is valid."""
    try:
        serialized = json.dumps(
            [0, event['pubkey'], event['created_at'], event['kind'],
             event['tags'], event['content']],
            separators=(',', ':'), ensure_ascii=False)
        digest = hashlib.sha256(serialized.encode('utf-8')).digest()
        if digest.hex() != event['id']:
            return False
        return schnorr_verify(digest, bytes.fromhex(event['pubkey']),
                              bytes.fromhex(event['sig']))
    except (KeyError, TypeError, ValueError):
        return False


# ----------------------------------------------------------------------
# Relays
# ----------------------------------------------------------------------

def _ws_proxy_kwargs(config, circuit='nostr'):
    """websocket-client proxy settings for Tor, or {} when Tor is off.

    The SOCKS credentials are not authentication - Tor's SOCKS port has none.
    They pick a circuit: IsolateSOCKSAuth puts each distinct username on its
    own. 'nostr' keeps relay traffic off the circuit the mempool requests use;
    a retry passes a fresh name to leave through a different exit.
    """
    if not config.get('nostr_use_tor', True):
        return {}
    from utils.technical_config import TOR_CONNECT_TIMEOUT
    return {
        'proxy_type': 'socks5h',
        'http_proxy_host': config.get('tor_socks_host', '127.0.0.1') or '127.0.0.1',
        'http_proxy_port': int(config.get('tor_socks_port', 9050) or 9050),
        'http_proxy_timeout': TOR_CONNECT_TIMEOUT,
        'http_proxy_auth': (f'mempaper-{circuit}', 'x'),
    }


def _query_relay(url, filters, config, deadline_s, circuit='nostr'):
    """Every event one relay returns for the filters, until EOSE or the deadline.

    Returns (events, error text or None, whether a retry on another circuit
    could help).
    """
    import websocket
    sub = uuid.uuid4().hex[:16]
    events = []
    deadline = time.monotonic() + deadline_s
    ws = None
    try:
        ws = websocket.create_connection(url, timeout=min(deadline_s, 30),
                                         **_ws_proxy_kwargs(config, circuit))
        ws.send(json.dumps(['REQ', sub] + filters))
        while time.monotonic() < deadline:
            ws.settimeout(max(1.0, deadline - time.monotonic()))
            raw = ws.recv()
            if not raw:
                break
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, list) or len(msg) < 2:
                continue
            if msg[0] == 'EVENT' and msg[1] == sub and len(msg) >= 3 and isinstance(msg[2], dict):
                events.append(msg[2])
            elif msg[0] in ('EOSE', 'CLOSED') and msg[1] == sub:
                break
        try:
            ws.send(json.dumps(['CLOSE', sub]))
        except Exception:
            pass
        return events, None, False
    except Exception as e:
        code, text, params = _describe_relay_error(e)
        return events, _error(url, code, text, **params), _exit_may_matter(e)
    finally:
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass


def _error(source, code, text, **params):
    """One fetch problem, for the status list.

    code names the kind of failure; the settings page shows its own text for
    it, in the page's language, and falls back to text - English, also what
    goes to the log - for codes it does not know.
    """
    return {'source': source, 'code': code, 'params': params, 'text': text}


def _exit_may_matter(e):
    """True for failures another Tor exit might not get.

    Relays behind Cloudflare drop or refuse some exits: the TLS handshake is
    cut off (SSLEOFError), the connection reset or lost, or a 403/429/503
    returned. Tor answers 'General SOCKS server failure' when the exit could
    not complete the connection, often because the relay blocks that exit.
    A timeout or a bad address is the same from every exit.
    """
    import ssl
    status = getattr(e, 'status_code', None)
    if status:
        return status in (403, 429, 503)
    text = str(e).lower()
    return (isinstance(e, (ssl.SSLError, ConnectionResetError, ConnectionAbortedError,
                           BrokenPipeError))
            or type(e).__name__ == 'WebSocketConnectionClosedException'
            or (type(e).__name__ == 'ProxyError' and 'general socks server failure' in text)
            or 'connection closed' in text or 'connection to remote host was lost' in text)


def _describe_relay_error(e):
    """(code, English text, params) for a relay failure. A refused handshake
    otherwise carries every response header, a TLS failure an OpenSSL source
    location."""
    import ssl
    status = getattr(e, 'status_code', None)
    text = str(e)
    if status:
        return 'relay_refused', f'HTTP {status} during handshake (relay down or refusing)', {'status': status}
    if isinstance(e, ssl.SSLEOFError) or 'UNEXPECTED_EOF' in text:
        return ('tls_closed', 'connection closed during TLS handshake '
                '(relay overloaded, or it refuses this Tor exit)', {})
    if isinstance(e, ssl.SSLCertVerificationError):
        return 'tls_cert', 'TLS certificate not valid', {}
    if isinstance(e, (ConnectionResetError, ConnectionAbortedError)):
        return 'reset', 'connection reset by the relay', {}
    if type(e).__name__ == 'WebSocketConnectionClosedException' or 'remote host was lost' in text.lower():
        return 'lost', 'connection lost while fetching', {}
    if isinstance(e, TimeoutError) or 'timed out' in text.lower():
        return 'timeout', 'timed out', {}
    if 'getaddrinfo' in text or 'name or service not known' in text.lower():
        return 'not_found', 'relay address not found', {}
    first = (text.splitlines() or [''])[0]
    return 'other', f'{type(e).__name__}: {first}'[:160], {}


def _author_filters(pubkeys, kinds, limit=None, since=None):
    """Relay filters covering pubkeys in groups of _AUTHORS_PER_FILTER.

    since: None, or a function of the group returning its since value.
    """
    filters = []
    for i in range(0, len(pubkeys), _AUTHORS_PER_FILTER):
        group = pubkeys[i:i + _AUTHORS_PER_FILTER]
        f = {'authors': group, 'kinds': kinds}
        if limit:
            f['limit'] = limit
        if since:
            f['since'] = since(group)
        filters.append(f)
    return filters


def _profile_filters(pubkeys):
    """Profile and relay-list filters for pubkeys.

    One kind per filter, each with a limit as large as its group: a relay
    otherwise applies its own default limit to the filter, and with both kinds
    for a hundred authors in one, part of the profiles never came back.
    """
    filters = []
    for kind in (0, 10002):
        for f in _author_filters(pubkeys, kinds=[kind]):
            f['limit'] = len(f['authors'])
            filters.append(f)
    return filters


def _profile_relays(config):
    return list(dict.fromkeys(configured_relays(config) + INDEXER_RELAYS))


def _write_relays(event):
    """The relays a NIP-65 relay list (kind 10002) says the author writes to."""
    out = []
    for tag in event.get('tags', []):
        if not (isinstance(tag, list) and len(tag) >= 2 and tag[0] == 'r' and isinstance(tag[1], str)):
            continue
        marker = tag[2] if len(tag) > 2 else None
        url = tag[1].strip().rstrip('/')
        if marker in (None, '', 'write') and url.lower().startswith('wss://') \
                and not _is_private_host(url) and len(url) <= 200 and url not in out:
            out.append(url)
    return out[:5]


def _profile_content(event):
    """The profile in a kind-0 event, or None if it is not readable."""
    try:
        meta = json.loads(event.get('content') or '{}')
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


def _name_of(meta):
    """Display name from a kind-0 profile. Clients disagree on the field."""
    for key in ('display_name', 'displayName', 'name', 'username'):
        value = str(meta.get(key) or '').strip()
        if value:
            return value[:64]
    return ''


def query_relays(relays, filters, config, extra=None):
    """Union of what every relay returns, deduplicated by event id.

    extra: {relay: filters} asked as well, each with its own filters. Their
    failures are logged but not returned: they are a bonus on top of the
    configured relays, and nothing the operator set up. How each one did is
    recorded, so one that keeps failing is left out for a while.

    Returns (events, errors). Relays are asked in parallel; a slow one costs
    its own deadline, not everyone's.
    """
    tasks = [(r, filters) for r in relays]
    tasks += [(r, f) for r, f in (extra or {}).items() if r not in relays and f]
    by_id = {}
    errors = []
    with ThreadPoolExecutor(max_workers=max(1, min(len(tasks), 8))) as pool:
        results = pool.map(lambda task: _query_with_retries(*task, config), tasks)
        for i, (events, err) in enumerate(results):
            if err:
                print(f'⚠️ Nostr relay: {err["source"]}: {err["text"]}')
            if i >= len(relays):
                _note_outbox_outcome(tasks[i][0], events, err)
            elif err:
                errors.append(err)
            for ev in events:
                if isinstance(ev.get('id'), str):
                    by_id.setdefault(ev['id'], ev)
    return list(by_id.values()), errors


def _query_with_retries(relay, filters, config):
    """(events, error) of one relay. Over Tor a refused or dropped connection is
    tried again on circuits of its own: the relay usually accepts another exit."""
    tor = config.get('nostr_use_tor', True)
    deadline = 90 if tor else 30
    events, err, exit_matters = _query_relay(relay, filters, config, deadline)
    for _ in range(_EXIT_RETRIES):
        if not (err and tor and exit_matters and not events):
            break
        print(f'🧅 Nostr relay: {relay}: {err["text"]} - retrying through another Tor exit')
        events, err, exit_matters = _query_relay(relay, filters, config, deadline,
                                                 circuit=f'nostr-{uuid.uuid4().hex[:8]}')
    return events, err


def _note_outbox_outcome(relay, events, err):
    pause = note_outbox_result(relay, None if events or not err else err)
    if pause:
        print(f'🟣 Nostr relay: {relay}: leaving it out for '
              f'{pause // 3600} h, the next relay takes its place')


# ----------------------------------------------------------------------
# Images
# ----------------------------------------------------------------------

def image_urls(event):
    """Image URLs in an event, in the order they appear."""
    urls = [_imeta_image_url(tag) for tag in event.get('tags', [])
            if isinstance(tag, list) and tag and tag[0] == 'imeta']
    content = event.get('content', '')
    if isinstance(content, str):
        links = (u.rstrip('.,;:!?') for u in _URL_RE.findall(content))
        urls += [u for u in links if _looks_like_image(u)]
    return list(dict.fromkeys(u for u in urls if u.lower().startswith(('http://', 'https://'))))


def _imeta_image_url(tag):
    """The URL of an imeta tag (NIP-92, NIP-68), '' if it is no image. The tag
    states the media type, so a URL without a file extension still counts."""
    fields = {}
    for item in tag[1:]:
        if isinstance(item, str) and ' ' in item:
            key, value = item.split(' ', 1)
            fields.setdefault(key, value)
    url = fields.get('url', '')
    return url if fields.get('m', '').startswith('image/') or _looks_like_image(url) else ''


def _looks_like_image(url):
    return urlparse(url).path.lower().endswith(_IMAGE_EXTENSIONS)


def _is_private_host(url):
    """True for a URL naming this device or the LAN by address.

    A note is a link anyone can write. Without this a signed note could make
    the device fetch from its own network. Names are not resolved: over Tor
    they cannot reach the LAN anyway, and that is the default.
    """
    host = (urlparse(url).hostname or '').lower()
    if not host or host == 'localhost' or host.endswith(('.local', '.lan', '.home', '.internal')):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def _http_proxies(config):
    if not config.get('nostr_use_tor', True):
        return None
    host = config.get('tor_socks_host', '127.0.0.1') or '127.0.0.1'
    port = config.get('tor_socks_port', 9050) or 9050
    endpoint = f'socks5h://{host}:{port}'
    return {'http': endpoint, 'https': endpoint}


def _download(url, config):
    """The image bytes, or raise. Capped at _MAX_DOWNLOAD_BYTES."""
    import requests
    tor = config.get('nostr_use_tor', True)
    with requests.get(url, stream=True, proxies=_http_proxies(config),
                      timeout=(60, 120) if tor else (10, 60),
                      headers={'User-Agent': 'Mozilla/5.0'}) as resp:
        resp.raise_for_status()
        if int(resp.headers.get('Content-Length') or 0) > _MAX_DOWNLOAD_BYTES:
            raise ValueError('image too large')
        buf = io.BytesIO()
        for chunk in resp.iter_content(64 * 1024):
            buf.write(chunk)
            if buf.tell() > _MAX_DOWNLOAD_BYTES:
                raise ValueError('image too large')
        return buf.getvalue()


class _TooManyPixels(ValueError):
    """The image is small to download but too big to decode here."""


def _open_downscaled(data, side):
    """The image in data, decoded no larger than needed for side pixels.

    For a JPEG, draft mode has the decoder skip straight to 1/2, 1/4 or 1/8
    scale: a 4000 px photo is never decoded in full, which on a Pi Zero is
    the difference between seconds and a fraction of one.
    """
    # A build of Pillow without one of the codecs does not know its name, and
    # open() raises KeyError for a format it does not know.
    Image.init()
    formats = [f for f in _IMAGE_FORMATS if f in Image.OPEN]
    try:
        img = Image.open(io.BytesIO(data), formats=formats)
    except Image.DecompressionBombError as e:
        raise _TooManyPixels(str(e)) from e
    # open() reads only the header; nothing is decoded before this check. A
    # progressive JPEG keeps its coefficients for every pixel however small it
    # is decoded, so it has the same limit as the other formats.
    w, h = img.size
    downscales = img.format == 'JPEG' and not img.info.get('progressive')
    if w * h > (_MAX_PIXELS_JPEG if downscales else _MAX_PIXELS):
        raise _TooManyPixels(f'{w}x{h} pixels')
    scale = side / max(w, h)
    if img.format == 'JPEG' and scale < 1:
        # The box in the image's own proportions: draft keeps both sides at
        # least this big, so a square box would hold a landscape photo at
        # half size where a quarter is enough.
        img.draft('RGB', (max(1, round(w * scale)), max(1, round(h * scale))))
    img.seek(0)
    # In place: the copying form holds a second full-size image in memory even
    # when there is nothing to rotate.
    ImageOps.exif_transpose(img, in_place=True)
    img.load()
    return img


def dhash(img):
    """256-bit difference hash of a PIL image, as an int."""
    small = img.convert('L').resize((_DHASH_SIZE + 1, _DHASH_SIZE), Image.LANCZOS)
    px = list(small.getdata())
    value = 0
    w = _DHASH_SIZE + 1
    for row in range(_DHASH_SIZE):
        for col in range(_DHASH_SIZE):
            value = (value << 1) | (px[row * w + col] < px[row * w + col + 1])
    return value


def _near_duplicate(dh, aspect, known):
    """What the image looks like, or None.

    known: iterable of (dhash int, aspect ratio, label). Returns the label of
    the first match and the bit distance, so a skip can be checked by hand.
    """
    for other, other_aspect, label in known:
        if other_aspect and abs(aspect - other_aspect) / other_aspect > _ASPECT_TOLERANCE:
            continue
        distance = (dh ^ other).bit_count()
        if distance <= _DHASH_MAX_DISTANCE:
            return label, distance
    return None


def _short_url(url):
    """host/…/last-segment: enough to find the image again, short enough to read."""
    parts = urlparse(url)
    tail = parts.path.rsplit('/', 1)[-1]
    if len(tail) > 24:
        tail = tail[:10] + '…' + tail[-10:]
    return f'{parts.hostname}/…/{tail}' if tail else (parts.hostname or url)


def _describe_error(e):
    """(code, English text, params) for a failed image download: a reason a
    person can act on, rather than an exception class name."""
    import requests
    from PIL import UnidentifiedImageError
    if isinstance(e, requests.HTTPError) and e.response is not None:
        status = e.response.status_code
        return 'http', f'HTTP {status} {e.response.reason or ""}'.strip(), {'status': status}
    if isinstance(e, requests.Timeout):
        return 'timeout', 'timed out', {}
    if isinstance(e, requests.ConnectionError):
        text = str(e).lower()
        if 'socks' in text or 'proxy' in text:
            return 'tor_refused', 'connection via Tor failed (host may block Tor)', {}
        if 'name or service' in text or 'resolve' in text or 'getaddrinfo' in text:
            return 'host_not_found', 'host not found', {}
        if 'ssl' in text or 'certificate' in text:
            return 'tls', 'TLS/certificate error', {}
        return 'connection', 'connection failed', {}
    if isinstance(e, UnidentifiedImageError):
        return 'not_image', 'not an image the server can read', {}
    if isinstance(e, _TooManyPixels):
        mp = _MAX_PIXELS // 1_000_000
        return 'too_many_pixels', f'more than {mp} megapixels', {'mp': mp}
    if isinstance(e, ValueError) and 'too large' in str(e):
        mb = _MAX_DOWNLOAD_BYTES // (1024 * 1024)
        return 'too_large', f'larger than {mb} MB', {'mb': mb}
    return 'other', f'{type(e).__name__}: {e}'[:160], {}


# ----------------------------------------------------------------------
# The store
# ----------------------------------------------------------------------

def _load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def card_theme(config):
    theme = config.get('nostr_card_theme', 'light')
    return theme if theme in ('light', 'dark') else 'light'


class NostrPostStore:
    """One per process: the pool must outlive ImageRenderer, which is rebuilt
    on every settings save.

    A post is a dict: key, event_id, pubkey, created_at, text, urls (image
    links), image (encoded bytes once downloaded, else None), attempts
    (download rounds so far), shown (count) and last_tick (pick counter when
    last shown).
    """

    def __init__(self):
        self.lock = threading.RLock()
        self._fetch_lock = threading.Lock()
        self._pool = {}
        self._window = POOL_WINDOW  # seconds; set from the config by fetch and pick
        self._archive = {}          # key -> post that has left the pool
        self._last_key = None       # key of the post shown last
        self._dismissed = set()
        self._seen_events = {}      # event_id -> created_at, handled for good
        self._recent_hashes = []    # (added_at, sha256, dhash, aspect, label)
        self._cursors = {}          # pubkey -> newest created_at seen
        self._profiles_fetched = 0.0
        self._preview_cache = {}    # (key, theme, width) -> (rendered_at, bytes)
        self._tick = 0
        self._migrated = False
        self._followed = set()
        self._per_account = DEFAULT_MAX_PER_ACCOUNT
        self._skip_sensitive = True
        self._image_only = set()
        # One image download at a time: a Pi Zero gains nothing from running
        # them side by side, and two picks of one post must not fetch it twice.
        self._image_lock = threading.Lock()
        # profiles.json is rewritten by the fetch, the follow import and the
        # lookups of the settings page; each re-reads and writes it under
        # this lock, so none overwrites what another just found.
        self._state_lock = threading.RLock()
        self._lookup_running = False
        self._prefetching = False
        # Recent picks, so one made for a pre-render that a newer post then
        # replaced can be taken back: path -> (key, shown, last_tick) before.
        self._picks = {}
        self.status = {'running': False, 'last_run': None, 'message': '',
                       'added': 0, 'duplicates': 0, 'errors': []}

    def configure(self, config):
        """Take the settings that shape the pool from the config."""
        with self.lock:
            self._window = pool_window(config)
            self._followed = {pk for pk, _ in configured_accounts(config)}
            self._per_account = max_per_account(config)
            self._skip_sensitive = bool(config.get('nostr_skip_sensitive', True))
            self._image_only = image_only_accounts(config)

    # -- picking --------------------------------------------------------

    def tick(self):
        """Count one image shown, whatever its source. The gap a post has to
        wait out is counted in these, so a meme in between counts too."""
        with self.lock:
            self._tick += 1

    def _eligible(self, post, tick):
        return post['last_tick'] is None or tick - post['last_tick'] > _MIN_GAP

    def _expire(self, now):
        for key, post in list(self._pool.items()):
            if now - post['created_at'] > self._window:
                del self._pool[key]
                self._archive[key] = post
        # The archive reaches at least as far back as the pool.
        archive_window = max(_ARCHIVE_WINDOW, self._window)
        for key, post in list(self._archive.items()):
            if now - post['created_at'] > archive_window:
                del self._archive[key]
        if len(self._archive) > _MAX_ARCHIVE:
            for key in sorted(self._archive, key=lambda k: self._archive[k]['created_at'])[:len(self._archive) - _MAX_ARCHIVE]:
                del self._archive[key]

    @property
    def _sample(self):
        """The newest post that has left the pool: the preview when it is empty."""
        return max(self._archive.values(), key=lambda p: p['created_at'], default=None)

    def _find(self, key):
        return self._pool.get(key) or self._archive.get(key)

    def _ranked(self, tick, now):
        """Pool posts in the order they would be picked at this tick, each with
        whether it may be picked at all.

        Never shown first, newest first. Then the ones shown longest ago - a
        round robin through the hour. Posts still waiting out their gap last.
        """
        self._expire(now)
        posts = list(self._pool.values())
        fresh = sorted((p for p in posts if p['last_tick'] is None), key=lambda p: -p['created_at'])
        again = sorted((p for p in posts if p['last_tick'] is not None and self._eligible(p, tick)),
                       key=lambda p: (p['last_tick'], -p['created_at']))
        waiting = sorted((p for p in posts if not self._eligible(p, tick)),
                         key=lambda p: p['last_tick'])
        return [(p, True) for p in fresh + again] + [(p, False) for p in waiting]

    def pick(self, config, now=None, relaxed=False):
        """Path of the card to show now, or None to fall back to a meme.

        relaxed: there is nothing else to show (memes are off or empty). The
        posts of the last day that have left the pool join in, so the panel
        rotates through them instead of repeating the post shown last; that
        one comes back only when there is no other post at all.
        """
        now = now or time.time()
        self.configure(config)
        skipped = set()
        # A post whose image cannot be had is passed over for the next one.
        for _ in range(6):
            with self.lock:
                ranked = [(p, ok) for p, ok in self._ranked(self._tick, now) if p['key'] not in skipped]
                eligible = [p for p, ok in ranked if ok]
                if eligible:
                    post = eligible[0]
                elif relaxed:
                    post = self._relaxed_choice(skipped)
                else:
                    post = None
            if post is None:
                return None
            if not self.ensure_image(post, config):
                skipped.add(post['key'])
                continue
            with self.lock:
                before = (post['key'], post['shown'], post['last_tick'])
                post['shown'] += 1
                post['last_tick'] = self._tick
                self._last_key = post['key']
            try:
                path = self._write_card(post, config, now)
            except Exception as e:
                print(f'⚠️ Nostr: could not render card {post["key"]}: {e}')
                return None
            with self.lock:
                self._picks[path] = before
                while len(self._picks) > 20:
                    self._picks.pop(next(iter(self._picks)))
            self.start_prefetch(config)
            return path
        return None

    def _relaxed_choice(self, skipped=()):
        """With nothing else to show: never-shown posts first, newest first,
        then the one shown longest ago - from the pool and the archive alike,
        and not the post shown last while there is any other."""
        everything = [p for p in list(self._pool.values()) + list(self._archive.values())
                      if p['key'] not in skipped]
        others = [p for p in everything if p['key'] != self._last_key] or everything
        if not others:
            return None
        return min(others, key=lambda p: (p['last_tick'] if p['last_tick'] is not None else -1,
                                          -p['created_at']))

    def is_unseen_choice(self, path):
        """True when path is the card of a post picked for its first showing."""
        with self.lock:
            record = self._picks.get(path)
            return bool(record) and record[1] == 0

    def revert_pick(self, path):
        """Undo a pick that will never be shown - a pre-render replaced by a
        newer post - so that post keeps its turn."""
        with self.lock:
            record = self._picks.pop(path, None)
            if not record:
                return
            post = self._find(record[0])
            if post is not None:
                post['shown'], post['last_tick'] = record[1], record[2]

    # -- images ---------------------------------------------------------

    def ensure_image(self, post, config, log=print):
        """Download the post's image if it has none yet. False when it cannot
        be had: unreachable for now, or, after _IMAGE_ATTEMPTS rounds or as a
        repost of an image already seen, never - the post is then dropped."""
        if post.get('image'):
            return True
        with self._image_lock:
            if post.get('image'):
                return True
            if post.get('dead'):
                return False
            failed = False
            for url in post.get('urls', []):
                try:
                    data = _download(url, config)
                    img = _open_downscaled(data, _MAX_HELD_SIDE)
                except Exception as e:
                    code, reason, params = _describe_error(e)
                    self._add_errors([_error(_short_url(url), code, reason, **params)])
                    log(f'⚠️ Nostr: could not download {url}: {reason}')
                    failed = True
                    continue
                if min(img.size) >= _MIN_SIDE:
                    return self._keep_image(post, url, data, img, log)
            post['attempts'] = post.get('attempts', 0) + 1
            if not failed or post['attempts'] >= _IMAGE_ATTEMPTS:
                # Nothing usable, or tried often enough.
                self._drop(post)
            return False

    def _keep_image(self, post, url, data, img, log):
        """Hold the image in memory for the post. False if it was seen before."""
        sha = hashlib.sha256(data).hexdigest()
        aspect = img.width / img.height
        dh = dhash(img)
        with self.lock:
            match = next((h[4] for h in self._recent_hashes if h[1] == sha), None)
            if match is None:
                near = _near_duplicate(dh, aspect, [(h[2], h[3], h[4]) for h in self._recent_hashes])
                match = near[0] if near else None
        if match:
            self.status['duplicates'] += 1
            log(f'↺ Nostr: skipped {url}, same image as {match}')
            self._drop(post)
            return False
        img.thumbnail((_MAX_HELD_SIDE, _MAX_HELD_SIDE), Image.LANCZOS)
        buf = io.BytesIO()
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            img.convert('RGBA').save(buf, 'PNG')
        else:
            img.convert('RGB').save(buf, 'JPEG', quality=88)
        with self.lock:
            self._recent_hashes.append((time.time(), sha, dh, aspect, f'post {post["event_id"][:12]}'))
            post['image'] = buf.getvalue()
        return True

    def _drop(self, post):
        with self.lock:
            post['dead'] = True
            self._pool.pop(post['key'], None)
            self._archive.pop(post['key'], None)

    def start_prefetch(self, config):
        """Fetch the images of the next posts in line, in the background."""
        with self.lock:
            if self._prefetching:
                return
            self._prefetching = True
        threading.Thread(target=self._prefetch, args=(config,), name='nostr-prefetch',
                         daemon=True).start()

    def _prefetch(self, config):
        try:
            with self.lock:
                ahead = [p for p, ok in self._ranked(self._tick + 1, time.time())
                         if ok and not p.get('image')][:_PREFETCH]
            for post in ahead:
                self.ensure_image(post, config, log=lambda *_: None)
            if ahead:
                self._fill_avatars(sorted({p['pubkey'] for p in ahead}), self._profiles(), config, len(ahead))
        except Exception as e:
            print(f'⚠️ Nostr: prefetch failed: {e}')
        finally:
            with self.lock:
                self._prefetching = False

    # -- cards ----------------------------------------------------------

    def _render(self, post, theme, now=None, image_only=None):
        """The post as the panel shows it: a post card, or for an account set
        to image only the picture alone, which the panel then lays out like a
        meme. image_only None: as the saved config says for its account."""
        from lib.nostr_card import render_card
        image = Image.open(io.BytesIO(post['image']))
        if image_only is None:
            image_only = post['pubkey'] in self._image_only
        if image_only:
            if image.mode in ('RGBA', 'LA', 'P'):
                # Transparency on white, as the panel would show it.
                rgba = image.convert('RGBA')
                flat = Image.new('RGB', image.size, 'white')
                flat.paste(rgba, mask=rgba.split()[-1])
                return flat
            return image.convert('RGB')
        profile = self._profiles().get(post['pubkey'], {})
        return render_card(image, profile.get('name') or npub(post['pubkey'])[:16] + '…',
                           post['text'], post['created_at'],
                           avatar_path=self._avatar_path(post['pubkey']), theme=theme, now=now)

    def _write_card(self, post, config, now):
        card = self._render(post, card_theme(config), now)
        os.makedirs(CARD_DIR, exist_ok=True)
        # A new file for every pick, never one rewritten in place. The block
        # render, the next block's pre-render and the precache each pick, often
        # the same post at the same moment: sharing one file (and one '.tmp')
        # interleaved their writes into a corrupt JPEG, or replaced a card a
        # renderer was still reading.
        name = f'{post["key"]}_{card_theme(config)}_{uuid.uuid4().hex[:8]}'
        path = os.path.join(CARD_DIR, name + '.jpg')
        tmp = os.path.join(CARD_DIR, name + '.tmp')
        try:
            card.save(tmp, 'JPEG', quality=92)
            os.replace(tmp, path)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        # Old cards go by age, not by count - see _CARD_MAX_AGE.
        for name in os.listdir(CARD_DIR):
            old = os.path.join(CARD_DIR, name)
            try:
                if now - os.path.getmtime(old) > _CARD_MAX_AGE:
                    os.remove(old)
            except OSError:
                pass
        return path

    def preview_jpeg(self, key, theme, width=None, config=None, image_only=None):
        """The card as JPEG bytes for the settings page, or None.

        image_only: True or False as the page's unsaved switch says, None for
        the saved setting of the post's account."""
        with self.lock:
            post = self._find(key)
        if post is None:
            return None
        # Only the cards the page actually scrolls to are asked for, so this
        # is where a post not yet in line gets its image.
        if not post.get('image') and (config is None or not self.ensure_image(post, config)):
            return None
        if image_only is None:
            image_only = post['pubkey'] in (image_only_accounts(config) if config is not None
                                            else self._image_only)
        cache_key = (key, theme, width, bool(image_only))
        cached = self._preview_cache.get(cache_key)
        # Rendering a card costs a Pi Zero about a second, and the settings
        # page asks for all of them. The age printed on a cached preview may
        # be a few minutes behind; the page shows the exact one under it.
        if cached and time.time() - cached[0] < _PREVIEW_CACHE_SECONDS:
            return cached[1]
        card = self._render(post, theme, image_only=image_only)
        if width and width < card.width:
            card = card.resize((width, round(card.height * width / card.width)), Image.LANCZOS)
        buf = io.BytesIO()
        card.save(buf, 'JPEG', quality=88)
        data = buf.getvalue()
        # Two sizes per post (grid and preview), so room for the pool and the
        # archive; past that the oldest go, not all at once.
        if len(self._preview_cache) >= 200:
            oldest = min(self._preview_cache, key=lambda k: self._preview_cache[k][0])
            del self._preview_cache[oldest]
        self._preview_cache[cache_key] = (time.time(), data)
        return data

    def dismiss(self, key):
        """Take a post out of the pool for good."""
        with self.lock:
            post = self._pool.pop(key, None) or self._archive.pop(key, None)
            if post is None:
                return False
            self._dismissed.add(post['event_id'])
            return True

    def overview(self, now=None, config=None):
        """The pool in pick order, for the settings page."""
        now = now or time.time()
        with self.lock:
            if config is not None:
                self.configure(config)
            # Ranked at the next tick: what the next pick would see.
            ranked = self._ranked(self._tick + 1, now)
            posts = []
            for i, (p, eligible) in enumerate(ranked):
                posts.append({
                    **self._describe(p),
                    'shown': p['shown'],
                    'state': 'next' if i == 0 and eligible else ('queued' if eligible else 'waiting'),
                    'expires_in': max(0, int(self._window - (now - p['created_at']))),
                })
            sample = self._describe(self._sample) if self._sample and not posts else None
            for entry, (p, _) in zip(posts, ranked):
                entry['ready'] = bool(p.get('image'))
            counts = {}
            for p in self._pool.values():
                counts[p['pubkey']] = counts.get(p['pubkey'], 0) + 1
        return {'posts': posts, 'sample': sample, 'counts': counts,
                'window_minutes': self._window // 60}

    def _describe(self, p):
        profile = self._profiles().get(p['pubkey'], {})
        return {'key': p['key'], 'note': note_id(p['event_id']), 'pubkey': p['pubkey'],
                'name': profile.get('name', ''), 'npub': npub(p['pubkey']),
                'created_at': p['created_at'], 'text': p['text'][:200],
                'image_only': p['pubkey'] in self._image_only}

    # -- fetching -------------------------------------------------------

    def _add_errors(self, errors):
        """Into the status list, each source and reason once: a relay that
        fails is asked for profiles and for posts, and would be listed twice."""
        known = {(e['source'], e['code']) for e in self.status['errors']}
        for e in errors:
            if (e['source'], e['code']) not in known:
                known.add((e['source'], e['code']))
                self.status['errors'].append(e)

    def fetch(self, config, log=print):
        """One fetch run. Returns the status dict. Never runs twice at once."""
        if not self._fetch_lock.acquire(blocking=False):
            return self.status
        try:
            self.status.update(running=True, message='', added=0, duplicates=0, errors=[])
            try:
                self._fetch(config, log)
            except Exception as e:
                self.status['message'] = f'{type(e).__name__}: {e}'
                log(f'⚠️ Nostr fetch failed: {e}')
            return self.status
        finally:
            self.status['running'] = False
            self.status['last_run'] = time.time()
            self._fetch_lock.release()

    def _migrate(self):
        """Free the space of the image store an earlier version kept under static/."""
        if self._migrated:
            return
        self._migrated = True
        if os.path.isdir(_LEGACY_DIR):
            shutil.rmtree(_LEGACY_DIR, ignore_errors=True)
            print('🧹 Nostr: removed the image store of the previous version')
        with contextlib.suppress(OSError):
            os.remove(_LEGACY_SHOWN)

    def _fetch(self, config, log):
        self._migrate()
        accounts = configured_accounts(config)
        now = int(time.time())
        with self.lock:
            self._prune_unfollowed({pk for pk, _ in accounts})
            self._expire(now)
        if not accounts:
            self.status['message'] = 'No accounts configured'
            return

        pubkeys = [pk for pk, _ in accounts]
        profiles = self._current_profiles(pubkeys, config, now)
        if profiles is None:
            self._report_no_relay(log)
            return

        # While the archive is short, go back further, to give a memes-off panel
        # something to rotate through and the settings page a preview.
        self.configure(config)
        with self.lock:
            self._expire(now)
            older_wanted = _ARCHIVE_FILL if len(self._archive) < _ARCHIVE_MIN else 0
        floor = now - max(self._window, _ARCHIVE_WINDOW if older_wanted else 0)
        events = self._query_posts(pubkeys, profiles, config, floor)
        if events is None:
            self._report_no_relay(log)
            return

        added = self._take_in(events, now, older_wanted, log)
        pool_size = self._tidy_after_fetch(events, now)
        self.status['added'] = added
        self.status['message'] = 'ok'
        # The posts next in line get their images now; the rest when their
        # turn comes, or never if they age out first.
        self._prefetch_now(config)
        # Every five minutes; a line for each quiet run would only fill the journal.
        if added or self.status['duplicates']:
            log(f'🟣 Nostr: {added} new post(s), {self.status["duplicates"]} duplicate(s) skipped, '
                f'{pool_size} in the pool')

    def _report_no_relay(self, log):
        self.status['message'] = 'No relay could be reached'
        log('⚠️ Nostr: no relay could be reached')

    def _current_profiles(self, pubkeys, config, now):
        """The stored profiles, for the name and avatar on each card, or None
        when they were due and no relay answered. Not looked up every run: they
        rarely change, and a new account is looked up straight away anyway."""
        profiles = self._profiles()
        if (now - self._profiles_fetched <= _PROFILE_REFRESH_SECONDS
                and all(pk in profiles for pk in pubkeys)):
            return profiles
        # Avatars newest-added first: the account list grows at its end.
        profiles, errors = self._lookup_profiles(pubkeys, config, _AVATARS_PER_RUN,
                                                 avatar_order=list(reversed(pubkeys)))
        self._add_errors(e for e in errors if e['source'] not in INDEXER_RELAYS)
        if len(errors) == len(_profile_relays(config)):
            return None
        self._profiles_fetched = now
        return profiles

    def _query_posts(self, pubkeys, profiles, config, floor):
        """The accounts' posts since the last run but not before floor, newest
        first, or None when no relay could be reached."""
        def filters_for(authors):
            # One filter per group of authors, from the oldest cursor in the
            # group; anything already handled is skipped by its event id.
            return _author_filters(
                authors, kinds=_IMAGE_KINDS, limit=_EVENT_LIMIT,
                since=lambda group: max(min(self._cursors.get(pk, 0) for pk in group) + 1, floor))

        # Plus the relays the followed accounts say they write to, each asked
        # only about the accounts that use it.
        relays = configured_relays(config)
        by_relay = {}
        for pk in pubkeys:
            for relay in profiles.get(pk, {}).get('relays', []):
                if relay not in relays:
                    by_relay.setdefault(relay, []).append(pk)
        extra = {relay: filters_for(by_relay[relay])
                 for relay in pick_outbox_relays(by_relay, _MAX_OUTBOX_RELAYS)}
        events, errors = query_relays(relays, filters_for(pubkeys), config, extra=extra)
        self._add_errors(errors)
        if len(errors) == len(relays) and not events:
            return None
        followed = set(pubkeys)
        return sorted((e for e in events if e.get('pubkey') in followed
                       and isinstance(e.get('created_at'), int)),
                      key=lambda e: -e['created_at'])

    def _take_in(self, events, now, older_wanted, log):
        """Put new posts into the pool, and up to older_wanted that are too old
        for it into the archive. Returns how many joined the pool."""
        added = 0
        for ev in events:
            in_window = now - ev['created_at'] <= self._window
            if not in_window and older_wanted <= 0:
                continue
            post = self._ingest(ev, now, log)
            if post is None:
                continue
            with self.lock:
                if in_window:
                    added += self._add_post(post)
                else:
                    self._archive[post['key']] = post
                    older_wanted -= 1
        return added

    def _tidy_after_fetch(self, events, now):
        """Move the cursors on and forget what has aged out. Returns the pool's size."""
        with self.lock:
            for ev in events:
                pk = ev['pubkey']
                self._cursors[pk] = max(self._cursors.get(pk, 0), ev['created_at'])
            cutoff = now - 2 * DAY
            self._seen_events = {k: t for k, t in self._seen_events.items() if t > cutoff}
            self._recent_hashes = [h for h in self._recent_hashes if now - h[0] <= _DUPLICATE_MEMORY]
            # Only previews of posts that are gone: the settings page would
            # have to render every other card again.
            live = set(self._pool) | set(self._archive)
            self._preview_cache = {k: v for k, v in self._preview_cache.items() if k[0] in live}
            return len(self._pool)

    def _ingest(self, ev, now, log=print):
        """The post for an event - text and image links only, no download -
        or None when it is not one to show: already handled, from someone not
        followed, without an image, marked sensitive, or not genuine."""
        eid = ev.get('id')
        created = ev.get('created_at')
        if not isinstance(eid, str) or eid in self._seen_events or eid in self._dismissed:
            return None
        if (ev.get('kind') not in _IMAGE_KINDS or ev.get('pubkey') not in self._followed
                or not isinstance(created, int) or created > now + 300):
            return None
        self._seen_events[eid] = created
        urls = [u for u in image_urls(ev) if not _is_private_host(u)]
        if not urls:
            return None
        if self._skip_sensitive and is_sensitive(ev):
            return None
        if not verify_event(ev):
            log(f'⚠️ Nostr: dropped event {eid[:12]} with a bad signature')
            return None
        return {
            'key': eid[:16], 'event_id': eid, 'pubkey': ev['pubkey'], 'created_at': created,
            'text': _post_text(ev.get('content', ''), image_urls(ev)),
            'urls': urls, 'image': None, 'attempts': 0, 'shown': 0, 'last_tick': None,
        }

    def _add_post(self, post):
        """Into the pool, within the per-account limit and the pool's size,
        newest kept. 1 when the post is in the pool afterwards, else 0. The
        caller holds the lock."""
        self._pool[post['key']] = post
        if self._per_account:
            mine = sorted((p for p in self._pool.values() if p['pubkey'] == post['pubkey']),
                          key=lambda p: -p['created_at'])
            for old in mine[self._per_account:]:
                del self._pool[old['key']]
        if len(self._pool) > _MAX_POOL:
            for key in sorted(self._pool, key=lambda k: self._pool[k]['created_at'])[:len(self._pool) - _MAX_POOL]:
                del self._pool[key]
        return 1 if post['key'] in self._pool else 0

    def ingest_live(self, event, config):
        """A post pushed by a relay over a live subscription. Returns the post
        when it joined the pool, else None."""
        now = int(time.time())
        with self.lock:
            post = self._ingest(event, now)
            if post is None or now - post['created_at'] > self._window:
                return None
            pk = post['pubkey']
            self._cursors[pk] = max(self._cursors.get(pk, 0), post['created_at'])
            if not self._add_post(post):
                return None
            self.status['live_added'] = self.status.get('live_added', 0) + 1
        self.start_prefetch(config)
        return post

    def _prefetch_now(self, config):
        """Prefetch in this thread, for the fetch run that is background already."""
        with self.lock:
            if self._prefetching:
                return
            self._prefetching = True
        self._prefetch(config)

    def _prune_unfollowed(self, followed):
        for posts in (self._pool, self._archive):
            for key in [k for k, p in posts.items() if p['pubkey'] not in followed]:
                del posts[key]
        for pk in self._cursors.keys() - followed:
            del self._cursors[pk]
        now = time.time()
        keep = set(followed)

        def prune(profiles):
            for pk in profiles.keys() - followed:
                if now - profiles[pk].get('checked', 0) < _KEEP_UNSAVED_PROFILE:
                    keep.add(pk)        # being added in the settings, probably
                else:
                    del profiles[pk]
        self._merge_profiles(prune)
        names = os.listdir(AVATAR_DIR) if os.path.isdir(AVATAR_DIR) else []
        for name in names:
            if os.path.splitext(name)[0] not in keep:
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(AVATAR_DIR, name))

    def clear(self):
        """Everything: pool, profiles, avatars, cards. For the factory reset."""
        with self.lock:
            self._pool.clear()
            self._archive.clear()
            self._last_key = None
            self._cursors.clear()
            self._seen_events.clear()
            self._recent_hashes.clear()
            self._preview_cache.clear()
            for path in (NOSTR_DIR, CARD_DIR, _LEGACY_DIR):
                shutil.rmtree(path, ignore_errors=True)

    # -- profiles -------------------------------------------------------

    def _apply_profiles(self, events, wanted, profiles, config, avatars=True):
        """Fold the newest signed kind-0 of each wanted author into profiles.

        With avatars, also download the profile picture when it changed;
        without, a changed picture only drops the stale copy, and
        _fill_avatars() fetches the new one when its turn comes.
        """
        newest = {}
        for ev in events:
            key = ev.get('pubkey'), ev.get('kind')
            if (key[0] in wanted and key[1] in (0, 10002)
                    and ev.get('created_at', 0) > newest.get(key, {}).get('created_at', -1)):
                newest[key] = ev
        for (pk, kind), ev in newest.items():
            known = profiles.get(pk, {})
            if kind == 10002:
                # Where the account publishes: used to find its posts.
                if known.get('relays_updated', -1) < ev['created_at'] and verify_event(ev):
                    profiles[pk] = {**known, 'relays': _write_relays(ev),
                                    'relays_updated': ev['created_at']}
            elif known.get('updated', -1) < ev['created_at'] or (avatars and not self._avatar_path(pk)):
                self._apply_profile(ev, known, profiles, config, avatars)

    def _apply_profile(self, ev, known, profiles, config, avatars):
        """Take the name and picture of one kind-0 event over, if it is genuine."""
        meta = _profile_content(ev) if verify_event(ev) else None
        if meta is None:
            return
        pk = ev['pubkey']
        picture = str(meta.get('picture') or '').strip()
        changed = picture != known.get('picture')
        if avatars and ((picture and changed) or not self._avatar_path(pk)):
            self._save_avatar(pk, picture, config)
        elif changed and self._avatar_path(pk):
            with contextlib.suppress(OSError):
                os.remove(self._avatar_path(pk))
        profiles[pk] = {**known, 'name': _name_of(meta), 'picture': picture, 'updated': ev['created_at']}

    def _names_from_own_relays(self, pubkeys, profiles, config):
        """Second pass for accounts still without a name: ask the relays their
        own relay list names. An indexer knows only part of the network, and
        a profile published only to its author's relays is found nowhere else.
        """
        by_relay = {}
        for pk in pubkeys:
            entry = profiles.get(pk, {})
            if entry.get('name'):
                continue
            for relay in entry.get('relays', []):
                by_relay.setdefault(relay, []).append(pk)
        if not by_relay:
            return
        busiest = pick_outbox_relays(by_relay, _MAX_OUTBOX_RELAYS * 2)
        extra = {}
        for relay in busiest:
            extra[relay] = [dict(f, limit=len(f['authors']))
                            for f in _author_filters(by_relay[relay], kinds=[0])]
        events, _ = query_relays([], [], config, extra=extra)
        self._apply_profiles(events, set(pubkeys), profiles, config, avatars=False)

    def _fill_avatars(self, pubkeys, profiles, config, budget):
        """Download up to budget missing avatars, in the order given."""
        for pk in pubkeys:
            if budget <= 0:
                return
            picture = profiles.get(pk, {}).get('picture')
            if picture and not self._avatar_path(pk):
                self._save_avatar(pk, picture, config)
                budget -= 1

    def follows_of(self, pubkey, config):
        """The accounts pubkey follows, from its newest signed contact list
        (NIP-02, kind 3), with their names looked up in bulk.

        Returns (list of {'pubkey', 'npub', 'name', 'avatar'}, error or None).
        Names are stored like any other profile, so the rows the page adds for
        them do not each ask the relays again. Avatars are left to the fetch.
        """
        relays = _profile_relays(config)
        events, errors = query_relays(relays, [{'kinds': [3], 'authors': [pubkey], 'limit': 5}], config)
        lists = sorted((e for e in events if e.get('kind') == 3 and e.get('pubkey') == pubkey),
                       key=lambda e: -e.get('created_at', 0))
        contact_list = next((e for e in lists if verify_event(e)), None)
        if contact_list is None:
            if len(errors) == len(relays):
                return [], 'No relay could be reached'
            return [], 'No follow list found for this account'

        follows = []
        for tag in contact_list.get('tags', []):
            if (isinstance(tag, list) and len(tag) >= 2 and tag[0] == 'p'
                    and isinstance(tag[1], str) and re.fullmatch(r'[0-9a-f]{64}', tag[1])
                    and tag[1] != pubkey and tag[1] not in follows):
                follows.append(tag[1])

        profiles = self._profiles()
        missing = [pk for pk in follows if pk not in profiles]
        if missing:
            profiles, _ = self._lookup_profiles(missing, config, 0)
        return [{'pubkey': pk, 'npub': npub(pk), 'name': profiles.get(pk, {}).get('name', ''),
                 'avatar': bool(self._avatar_path(pk))} for pk in follows], None

    @staticmethod
    def _avatar_path(pubkey):
        path = avatar_file(pubkey)
        return path if path and os.path.exists(path) else None

    @staticmethod
    def _save_avatar(pubkey, url, config):
        """Store a small copy of the profile picture, so neither the card nor
        the settings page has to reach the image host each time."""
        path = avatar_file(pubkey)
        if (not path or not url or not url.lower().startswith(('http://', 'https://'))
                or _is_private_host(url)):
            return
        try:
            img = _open_downscaled(_download(url, config), 256)
            img = ImageOps.fit(img.convert('RGB'), (128, 128), Image.LANCZOS)
            os.makedirs(AVATAR_DIR, exist_ok=True)
            img.save(path, 'JPEG', quality=88)
        except Exception as e:
            print(f'⚠️ Nostr: could not fetch avatar for {pubkey[:12]}: {e}')

    @staticmethod
    def _profiles():
        return _load_json(_STATE_PATH, {}).get('profiles', {})

    def resolve_profile(self, pubkey, config):
        """Name and avatar of one account, asking the relays if not yet known.

        For the settings page, which shows who an npub is as soon as it is
        typed in. Returns {'name', 'npub', 'avatar'}; avatar is a bool.
        """
        known = self._profiles().get(pubkey)
        if (known is None
                or (not known.get('name') and time.time() - known.get('checked', 0) > _TYPED_RETRY)
                or (known.get('picture') and not self._avatar_path(pubkey))):
            self._lookup_profiles([pubkey], config, 1)
        p = self._profiles().get(pubkey, {})
        return {'name': p.get('name', ''), 'npub': npub(pubkey),
                'avatar': bool(self._avatar_path(pubkey))}

    def profiles_for(self, pubkeys, config):
        """Name and avatar of many accounts at once, from what is stored.

        For the account list: answered straight away, without asking a relay.
        Accounts still without a name, or without the avatar their profile
        names, are looked up in one background round; the page asks again a
        little later. Returns (results by pubkey, whether a lookup runs).
        """
        profiles = self._profiles()
        now = time.time()
        avatars = {pk: bool(self._avatar_path(pk)) for pk in pubkeys}
        # Profiles to ask the relays for: accounts never looked up - the ones
        # just added - first, then those still without a name whose last try
        # is a while ago.
        new = [pk for pk in pubkeys if pk not in profiles]
        nameless = [pk for pk in pubkeys if pk in profiles and not profiles[pk].get('name')
                    and now - profiles[pk].get('checked', 0) > _NO_PROFILE_RETRY]
        # New accounts get a round of their own: bundled with hundreds of
        # nameless ones, the account just typed in waited for all of them.
        lookup = (new or nameless)[:_LOOKUP_BATCH]
        # Avatars a known profile names but that are not stored yet: fetched on
        # their own, a few at a time, and without holding the page in
        # "looking up" - otherwise every reload of a long list started another
        # round for the same hundreds of accounts.
        missing_avatars = [pk for pk in reversed(pubkeys)
                           if profiles.get(pk, {}).get('picture') and not avatars[pk]]
        results = {pk: {'name': profiles.get(pk, {}).get('name', ''), 'npub': npub(pk),
                        'avatar': avatars[pk]} for pk in pubkeys}
        if lookup:
            self._start_lookup(lookup, config)
        elif missing_avatars:
            self._start_avatar_fill(missing_avatars, config)
        with self.lock:
            return results, bool(lookup) or self._lookup_running

    def _start_avatar_fill(self, pubkeys, config):
        """Up to _LOOKUP_AVATARS missing avatars in the background, at most
        one such round a minute."""
        with self.lock:
            if (getattr(self, '_avatars_running', False)
                    or time.time() - getattr(self, '_avatars_filled_at', 0) < 60):
                return
            self._avatars_running = True
            self._avatars_filled_at = time.time()

        def run():
            try:
                self._fill_avatars(pubkeys, self._profiles(), config, _LOOKUP_AVATARS)
            except Exception as e:
                print(f'⚠️ Nostr: avatar fill failed: {e}')
            finally:
                with self.lock:
                    self._avatars_running = False
        threading.Thread(target=run, name='nostr-avatars', daemon=True).start()

    def _start_lookup(self, pubkeys, config):
        with self.lock:
            if self._lookup_running:
                return
            self._lookup_running = True

        def run():
            try:
                self._lookup_profiles(pubkeys, config, 0)
            except Exception as e:
                print(f'⚠️ Nostr: profile lookup failed: {e}')
            finally:
                with self.lock:
                    self._lookup_running = False
            # Names are in; avatars of these accounts follow, the newest first,
            # without the page waiting on them.
            self._start_avatar_fill(list(reversed(pubkeys)), config)
        threading.Thread(target=run, name='nostr-profiles', daemon=True).start()

    def _merge_profiles(self, update):
        """Run update(profiles) on the stored profiles and write them back,
        re-read under the state lock so no other writer's work is lost.
        Returns the profiles as written."""
        with self._state_lock:
            state = _load_json(_STATE_PATH, {})
            profiles = state.setdefault('profiles', {})
            before = json.dumps(profiles, sort_keys=True)
            update(profiles)
            if json.dumps(profiles, sort_keys=True) != before:
                os.makedirs(NOSTR_DIR, exist_ok=True)
                atomic_write_json(_STATE_PATH, state, ensure_ascii=False)
            return dict(profiles)

    def _lookup_profiles(self, pubkeys, config, avatars, avatar_order=None):
        """Ask the relays for these accounts' profiles and relay lists, and
        merge what they say into the stored profiles. All network work runs
        outside any lock; only the merge takes one.

        Returns (profiles as stored afterwards, errors of the configured
        relays).
        """
        wanted = set(pubkeys)
        working = {pk: dict(v) for pk, v in self._profiles().items() if pk in wanted}
        events, errors = query_relays(_profile_relays(config), _profile_filters(list(pubkeys)), config)
        self._apply_profiles(events, wanted, working, config, avatars=False)
        self._names_from_own_relays(list(pubkeys), working, config)
        now = int(time.time())

        def merge(profiles):
            for pk in pubkeys:
                new = working.get(pk, {})
                old = profiles.get(pk, {})
                merged = dict(old)
                if new.get('updated', 0) >= old.get('updated', 0):
                    for key in ('name', 'picture', 'updated'):
                        if key in new:
                            merged[key] = new[key]
                if new.get('relays_updated', -1) > old.get('relays_updated', -1):
                    merged['relays'] = new['relays']
                    merged['relays_updated'] = new['relays_updated']
                merged.setdefault('name', '')
                merged.setdefault('picture', '')
                merged.setdefault('updated', 0)
                # Remembered even without a profile, so it is not asked for
                # again on every page load - see _NO_PROFILE_RETRY.
                merged['checked'] = now
                profiles[pk] = merged
        stored = self._merge_profiles(merge)
        if avatars:
            self._fill_avatars(avatar_order or list(pubkeys), stored, config, avatars)
        return stored, errors


def _post_text(content, urls):
    from lib.nostr_card import post_text
    return post_text(content, urls)


_store = None
_store_lock = threading.Lock()


def get_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = NostrPostStore()
        return _store
