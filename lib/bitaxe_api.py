"""
Bitaxe Miner API Module

Handles fetching hashrate data from Bitaxe miners and integrating with
block reward monitoring for valid blocks count.
Based on fetch_bitaxe_hashrate.py reference implementation.

"""

import ipaddress
from utils.http_session import http_session


def _split_port(value):
    """(host, port) of "host", "host:port" or "[v6]:port"; the port is None if
    there is none. Raises ValueError if the text is none of these."""
    if value.startswith('['):
        host, bracket, rest = value[1:].partition(']')
        if not bracket or (rest and not rest.startswith(':')):
            raise ValueError('malformed address')
        return host, rest[1:] if rest else None
    if value.count(':') == 1:
        host, port = value.split(':')
        return host, port
    return value, None  # a bare IPv6 literal has several colons


def parse_miner_address(raw) -> str | None:
    """Validate a Bitaxe address and return a safe "host" / "host:port", else None.

    A miner address is interpolated straight into a request URL, and comes from
    the miner table in config or the path of /api/bitaxe/<ip>/best-diff. Anything
    but a literal IPv4/IPv6 address with an optional port is refused, so that a
    scheme, path, query, credentials or hostname can never reach the URL (SSRF).

    Loopback, link-local (169.254.169.254 is the cloud metadata address),
    multicast, reserved and unspecified addresses are rejected as well: they are
    the usual SSRF pivots and are never a real miner. Private ranges stay allowed
    because that is exactly where a Bitaxe lives.
    """
    if not isinstance(raw, str):
        return None
    try:
        host, port = _split_port(raw.strip())
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    if port is not None and not (port.isdigit() and 1 <= int(port) <= 65535):
        return None
    if (addr.is_loopback or addr.is_link_local or addr.is_multicast
            or addr.is_unspecified or addr.is_reserved):
        return None

    netloc = f'[{addr.compressed}]' if addr.version == 6 else addr.compressed
    return f'{netloc}:{port}' if port else netloc


def _parse_diff_value(raw) -> float:
    """Parse a difficulty value that may be numeric or a suffixed string (e.g. '156M')."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return 0.0
        suffixes = {'k': 1e3, 'K': 1e3, 'M': 1e6, 'G': 1e9, 'T': 1e12, 'P': 1e15}
        if raw[-1] in suffixes:
            try:
                return float(raw[:-1]) * suffixes[raw[-1]]
            except ValueError:
                return 0.0
        try:
            return float(raw)
        except ValueError:
            return 0.0
    return 0.0


# Averaged hashrate fields in order of preference. AxOS names them
# differently depending on the firmware version.
_HASHRATE_AVERAGES = (
    ("hashRate_5min", "5m avg"), ("hashRate_5m", "5m avg"),
    ("hashRate_10min", "10m avg"), ("hashRate_10m", "10m avg"),
    ("hashRate_15min", "15m avg"), ("hashRate_15m", "15m avg"),
    ("avgHashRate", "avg"),
)


def _average_hashrate(data: dict) -> tuple[float, str]:
    """(GH/s, label) of the preferred average, else the instantaneous value."""
    for field, label in _HASHRATE_AVERAGES:
        value = float(data.get(field) or 0)
        if value > 0:
            return value, label
    return float(data.get("hashRate", 0)), "current"


class BitaxeAPI:
    """API client for Bitaxe miner monitoring and hashrate aggregation."""

    # Class-level cache: persists across ImageRenderer re-instantiations.
    # Keyed by miner IP; stores last known best_diff when the device was online.
    _best_diff_cache: dict[str, float] = {}

    def __init__(self, config: dict | None = None):
        """
        Initialize Bitaxe API client.

        Args:
            config: Application configuration dictionary
        """
        self.config = config or {}

        bitaxe_table = self.config.get("bitaxe_miner_table", [])
        self.miner_ips = [entry.get("address", "").strip() for entry in bitaxe_table
                        if isinstance(entry, dict) and entry.get("address", "").strip()]

        active = set(self.miner_ips)
        for ip in list(BitaxeAPI._best_diff_cache.keys()):
            if ip not in active:
                del BitaxeAPI._best_diff_cache[ip]

    def get_miner_info(self, ip: str, timeout: int = 5) -> dict:
        """
        Get detailed info from a single Bitaxe miner.

        Args:
            ip: IP address of the miner
            timeout: Request timeout in seconds

        Returns:
            Dictionary with miner information
        """
        target = parse_miner_address(ip)
        if target is None:
            print(f"⚠️ Rejected invalid Bitaxe address: {ip!r}")
            return {
                "ip": ip, "hashrate_ghs": 0, "power": 0, "temp": 0,
                "fan_speed": 0, "frequency": 0, "voltage": 0, "best_diff": 0,
                "online": False, "error": "invalid miner address",
            }

        try:
            # allow_redirects=False: a redirect would let the miner point the
            # request back at a host this validation just excluded.
            response = http_session().get(f"http://{target}/api/system/info",
                                    timeout=timeout, allow_redirects=False)
            response.raise_for_status()
            data = response.json()

            best_diff = _parse_diff_value(data.get("bestDiff") or data.get("bestSessionDiff", 0))
            if best_diff > 0:
                BitaxeAPI._best_diff_cache[ip] = best_diff

            hashrate_avg_ghs, hashrate_avg_label = _average_hashrate(data)
            return {
                "ip": ip,
                "hashrate_ghs": data.get("hashRate", 0),
                "hashrate_avg_ghs": hashrate_avg_ghs,
                "hashrate_avg_label": hashrate_avg_label,
                "power": data.get("power", 0),
                "temp": data.get("temp", 0),
                "fan_speed": data.get("fanSpeed", 0),
                "frequency": data.get("frequency", 0),
                "voltage": data.get("voltage", 0),
                "best_diff": best_diff,
                "online": True
            }
        except Exception as e:
            print(f"⚠️ Error fetching info from {ip}: {e}")
            return {
                "ip": ip,
                "hashrate_ghs": 0,
                "power": 0,
                "temp": 0,
                "fan_speed": 0,
                "frequency": 0,
                "voltage": 0,
                "best_diff": BitaxeAPI._best_diff_cache.get(ip, 0),
                "online": False,
                "error": str(e)
            }

    def fetch_bitaxe_stats(self) -> dict[str, str | float | int | list] | None:
        """
        Fetch comprehensive statistics from all configured Bitaxe miners.

        Returns:
            Dict containing:
            - total_hashrate_ghs: Total hashrate in GH/s
            - total_hashrate_ths: Total hashrate in TH/s
            - miners_online: Number of online miners
            - miners_total: Total number of configured miners
            - miners: List of individual miner stats
            - valid_blocks: Count of valid blocks found (from block monitor)
            - error: Error message if fetch failed
        """
        if not self.miner_ips:
            return {"error": "No Bitaxe miner IPs configured"}

        try:
            miners = [self.get_miner_info(ip) for ip in self.miner_ips]
            online = [miner for miner in miners if miner["online"]]
            hashrate_ghs = sum(miner["hashrate_ghs"] for miner in online)
            return {
                "total_hashrate_ghs": hashrate_ghs,
                "total_hashrate_ths": hashrate_ghs / 1000,
                "miners_online": len(online),
                "miners_total": len(miners),
                "miners": miners,
                "valid_blocks": self._get_valid_blocks_count(),
                "best_difficulty": max((float(miner.get("best_diff", 0)) for miner in online), default=0.0)
            }

        except Exception as e:
            return {"error": f"Failed to fetch Bitaxe stats: {e}"}

    def _get_valid_blocks_count(self) -> int:
        """
        Get valid blocks count from the block monitor.

        Returns:
            Number of valid blocks found, 0 if not available
        """
        try:
            from lib.block_monitor import get_block_monitor
            if monitor := get_block_monitor():
                return monitor.get_valid_blocks_count()
        except Exception as e:
            print(f"⚠️ Could not get valid blocks count: {e}")
        return 0
