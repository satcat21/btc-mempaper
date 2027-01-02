"""Reaching the mempool instance: addresses, proxies and timeouts, with and
without Tor; and the resolutions of the supported panels.
"""

import secrets
from urllib.parse import quote

from utils.tor_recovery import current_identity


# Known public mempool onion services, offered as presets in the config UI.
# The user can always type their own address instead — self-hosted mempool
# instances commonly run behind their own hidden service.
#
# Verify any address here against the operator's own site before trusting it.
# A v3 onion address *is* the service's public key plus a checksum, so a
# corrupted one fails to connect rather than silently reaching an impostor.
MEMPOOL_ONION_PRESETS = [
    {
        "id": "official",
        "label": "mempool.space (official)",
        "host": "mempoolhqx4isw62xs7abwphsq7ldayuidyx2v2oethdhhj6mlo2r6ad.onion",
        "use_https": False,   # onion services carry their own encryption
        "port": 80,
    },
]

MEMPOOL_DEFAULT_ONION = MEMPOOL_ONION_PRESETS[0]["host"]

# Retired onion addresses of the presets above.
#
# The preset list ships in code, so a software update always carries the current
# address — but a user who already picked the old one has it saved in
# config.json, which updates never touch. Listing the retired address here lets
# validate_config() migrate those installs on the next save or startup, instead
# of silently leaving them pointed at a dead service.
#
# When the official address changes: move the old value into this set and put
# the new one in MEMPOOL_ONION_PRESETS. Nothing else needs to change.
MEMPOOL_ONION_SUPERSEDED = {
    # "oldaddress....onion",
}


def normalize_host(host):
    """Strip scheme, path and trailing slash from a pasted URL.

    mempool_host holds a bare hostname — the scheme comes from
    mempool_use_https and build_mempool_api_url() appends /api. Users
    understandably paste a whole URL, which would otherwise produce
    "http://http://host//api".
    """
    h = str(host or "").strip()
    if not h:
        return ""
    for scheme in ("http://", "https://"):
        if h.lower().startswith(scheme):
            h = h[len(scheme):]
            break
    return h.split("/", 1)[0].strip()


def is_onion_host(host):
    """True when host is a Tor hidden service address."""
    return normalize_host(host).lower().endswith(".onion")


def build_mempool_proxies(config):
    """Build a requests-style proxy dict for reaching the mempool host over Tor.

    Returns None when Tor routing is off, so callers can pass the result straight
    through to requests without branching.

    Scoped deliberately to mempool traffic only. Tor refuses to route private
    addresses, so applying this process-wide would break Bitaxe polling on the
    LAN — see the Bitaxe client, which never receives these proxies.

    socks5h (rather than socks5) hands hostname resolution to the proxy, which
    is required for .onion names: the local resolver cannot resolve them.

    The credentials are not authentication — tor's SOCKS port has none. They
    select a circuit: IsolateSOCKSAuth is on by default, so changing the
    username moves subsequent requests onto a fresh path. tor_recovery owns
    when that happens; here we only stamp whatever the current identity is.
    """
    if not config or not config.get("mempool_use_tor", False):
        return None

    host = config.get("tor_socks_host", "127.0.0.1") or "127.0.0.1"
    port = config.get("tor_socks_port", 9050) or 9050
    user, password = current_identity()
    endpoint = f"socks5h://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    return {"http": endpoint, "https": endpoint}


def build_isolated_mempool_proxies(config, tag=None):
    """Proxies putting one request on a circuit nothing else shares.

    build_mempool_proxies() deliberately keeps one identity for all mempool
    traffic: for hiding who is asking, a second circuit to the same host adds
    nothing. Grouping is a different question. Every address of one wallet is
    asked about at one server, and under a shared identity those lookups leave
    by one exit with one source address - so the operator can read them as one
    client's, and therefore as one wallet's, however they are ordered or
    spaced. A distinct SOCKS username per lookup puts each on its own circuit,
    which also gives it its own connection, because requests pools by proxy
    URL. The server then sees unrelated clients asking about single addresses.

    Costs a circuit build per call, so it is for the scan of somebody else's
    instance, not for ordinary polling of the user's own.

    Returns None when Tor is off, in which case there is nothing to isolate
    with: on a public instance without Tor the lookups share a source address
    and the grouping cannot be hidden at all.

    The username is an opaque random token. Tor only ever compares these for
    equality, so it needs no meaning, and a name that carried one would say
    which program is asking. That stays out of the device's tor logs, and out
    of the one case where the credential leaves the machine at all: SOCKS
    username/password auth is not encrypted, so pointing tor_socks_host at a
    daemon on another host puts it on that network in the clear.
    """
    if not config or not config.get("mempool_use_tor", False):
        return None

    host = config.get("tor_socks_host", "127.0.0.1") or "127.0.0.1"
    port = config.get("tor_socks_port", 9050) or 9050
    # 64 bits, so lookups do not collide onto a shared circuit by accident.
    user = secrets.token_hex(8) if tag is None else f"{tag:x}"
    endpoint = f"socks5h://{quote(user, safe='')}:x@{host}:{port}"
    return {"http": endpoint, "https": endpoint}


def apply_tor_identity(proxies):
    """Restamp a proxies dict with the current circuit identity.

    For callers that built their proxies once and kept them: a rotation has to
    reach them too, or they carry on down the path that just failed. Returns
    the input untouched when Tor is off.
    """
    if not proxies:
        return proxies

    user, password = current_identity()
    userinfo = f"{quote(user, safe='')}:{quote(password, safe='')}@"
    restamped = {}
    for scheme, endpoint in proxies.items():
        head, _, tail = str(endpoint).partition("://")
        if not tail:
            restamped[scheme] = endpoint
            continue
        # Drop any identity already in there before stamping the current one.
        restamped[scheme] = f"{head}://{userinfo}{tail.rpartition('@')[2]}"
    return restamped


# How long a request routed through Tor may take to reach the point where the
# server answers. Tor sets this floor, not us:
#
#   - After a run of circuit timeouts, tor discards what it learned about the
#     network and resets its adaptive CircuitBuildTimeout to the conservative
#     60 s default ("Resetting timeout to 60000ms" in tor's log).
#   - A failed circuit is not a failed request. Tor retries on a fresh path and
#     only gives up at SocksTimeout, 120 s by default.
#
# A client deadline under those two numbers aborts attempts tor is still
# working on, and does it forever, so a merely slow network reads as a total
# outage until circuits happen to get fast again.
TOR_CONNECT_TIMEOUT = 130


def build_mempool_ws_proxy_kwargs(config):
    """Proxy kwargs for websocket-client's run_forever().

    Mirrors build_mempool_proxies() for the WebSocket path. Returns {} when Tor
    is off so callers can splat it unconditionally.

    http_proxy_timeout is set explicitly because python-socks otherwise applies
    its own 60 s default — see TOR_CONNECT_TIMEOUT for why that number is the
    wrong one.
    """
    if not config or not config.get("mempool_use_tor", False):
        return {}

    return {
        "proxy_type": "socks5h",
        "http_proxy_host": config.get("tor_socks_host", "127.0.0.1") or "127.0.0.1",
        "http_proxy_port": int(config.get("tor_socks_port", 9050) or 9050),
        "http_proxy_timeout": TOR_CONNECT_TIMEOUT,
        # Circuit selection, not authentication — see build_mempool_proxies().
        # The kwargs are rebuilt for every reconnect, so a rotation between
        # attempts puts the next one on a different path.
        "http_proxy_auth": current_identity(),
    }


def mempool_request_timeout(base, proxies):
    """requests timeout for a mempool call, widened when it goes over Tor.

    Returns base unchanged for a LAN or clearnet instance, where the call sites'
    own numbers are right, and a (connect, read) pair over Tor.

    Splitting the two matters: reaching an onion costs a circuit build and a
    descriptor lookup, which is what needs the long deadline, while data over
    an already-established circuit is merely slow rather than minutes-slow. A
    single scaled scalar would have to be as long as the connect budget and
    would then let a stalled transfer hold the caller for two minutes.
    """
    if not proxies:
        return base
    return (TOR_CONNECT_TIMEOUT, max(base * 3, 30))


def build_mempool_api_url(host, port, use_https=False):
    """
    Build a mempool API base URL, handling domain vs IP and standard ports.

    Args:
        host: Hostname or IP address
        port: Port number (str or int)
        use_https: Whether to use HTTPS

    Returns:
        Base URL string like "https://mempool.example.com/api"
    """
    protocol = "https" if use_https else "http"
    port_str = str(port)
    is_domain = "." in host and not host.replace(".", "").isdigit()

    if is_domain and port_str in ("80", "443"):
        return f"{protocol}://{host}/api"
    return f"{protocol}://{host}:{port_str}/api"


# Native resolution of each panel, width x height in landscape orientation.
DEVICE_DIMENSIONS = {
    "epd13in3E": (1600, 1200),
    "epd13in3k": (1600, 1200),
    "epd7in3f":  (800,  480),
    "waveshare_epd.epd13in3E": (1600, 1200),
    "waveshare_epd.epd13in3k": (1600, 1200),
    "waveshare_epd.epd7in3f":  (800,  480),
    "waveshare_epd.epd5in83_v2": (648, 480),
    "waveshare_epd.epd4in2":   (400, 300),
    "waveshare_epd.epd2in7":   (264, 176),
    "inky.auto":               (600, 448),
    "inky.impression":         (600, 448),
    "inky.what_red":           (400, 300),
    "inky.what_yellow":        (400, 300),
    "inky.what_black":         (400, 300),
    "omni_epd.mock":           (800, 600),
}
