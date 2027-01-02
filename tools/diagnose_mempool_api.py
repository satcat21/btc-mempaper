#!/usr/bin/env python3
"""
Mempool API Diagnostics Tool

Tests which REST API endpoints are available on your mempool instance
to determine if it's a full Mempool.space backend or just Electrs.
"""

import sys
import os
import time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests
from requests.auth import HTTPBasicAuth
from managers.config_manager import ConfigManager
from utils.technical_config import build_mempool_api_url


# (name, path, needed by the dashboard)
_ENDPOINTS = (
    ("Block height", "/blocks/tip/height", True),
    ("Block hash", "/blocks/tip/hash", True),
    ("Price data", "/v1/prices", True),
    ("Fee recommendations", "/v1/fees/recommended", True),
    ("Precise fees (sub-1 sat/vB)", "/v1/fees/precise", False),
    ("Network hashrate", "/v1/mining/hashrate/1m", True),
    ("Difficulty adjust", "/v1/difficulty-adjustment", False),
    ("Mempool info", "/mempool", False),
    ("Address stats (wallet monitoring)", "/address/1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", False),
)

_WALLET_HELP = """
❌ WALLET MONITORING NOT SUPPORTED
   Your mempool instance does not provide the /api/address/ endpoint.

🔧 COMMON FIXES:

1. Check Mempool backend Electrum connection:
   sudo nano /home/mempool/mempool/backend/mempool-config.json
   Ensure "ELECTRUM": { "HOST": "127.0.0.1", "PORT": 50001, "TLS_ENABLED": false }
   Then restart: sudo systemctl restart mempool

2. Use public Mempool.space API temporarily:
   mempool_host: mempool.space  |  mempool_use_https: true  |  mempool_rest_port: 443
   (Public API has rate limits.)

3. Disable wallet monitoring: set show_wallet_balances_block: false in config"""


def _probe(url, **kwargs):
    """Request an endpoint. Returns (whether it works, what to print)."""
    started = time.time()
    try:
        status = requests.get(url, timeout=10, **kwargs).status_code
    except requests.exceptions.Timeout:
        return False, "⏱️  Timeout"
    except requests.exceptions.ConnectionError:
        return False, "🔌 Connection failed"
    except Exception as e:
        return False, f"❌ {type(e).__name__}"
    if status == 200:
        return True, f"✅ OK  ({round((time.time() - started) * 1000)} ms)"
    return False, {401: "🔑 Unauthorized (check credentials)",
                   404: "❌ Not found (404)"}.get(status, f"⚠️  HTTP {status}")


def _print_analysis(results):
    """What the results mean for the dashboard."""
    print()
    print("=" * 60)
    print("🔎 ANALYSIS:")
    print("=" * 60)

    missing = [name for name in ("Block height", "Price data", "Fee recommendations") if not results[name]]
    if missing:
        print(f"❌ Core endpoints failing: {', '.join(missing)}")
        print("   Check that mempool is running and the host/port config is correct.")
    else:
        print("✅ Core endpoints (block, price, fees) are working.")

    if results["Address stats (wallet monitoring)"]:
        print("✅ Address endpoint available — wallet monitoring will work.")
    else:
        print(_WALLET_HELP)

    if not results["Network hashrate"]:
        print("\n⚠️  Network hashrate endpoint unavailable — network stats block may show '…'.")
    print()


def main():
    """Test which endpoints are available on the configured mempool instance."""
    print("🔍 Mempool API Diagnostics Tool")
    print("=" * 60)

    config = ConfigManager().get_current_config()
    host = config.get("mempool_host", "127.0.0.1")
    port = config.get("mempool_rest_port", 4081)
    use_https = config.get("mempool_use_https", False)
    username = config.get("mempool_username", "")
    password = config.get("mempool_password", "")
    auth = HTTPBasicAuth(username, password) if username and password else None
    base_url = build_mempool_api_url(host, port, use_https)

    print(f"\n📡 Testing mempool instance: {base_url}")
    print(f"   Host: {host}  Port: {port}  HTTPS: {use_https}")
    if auth:
        print(f"   Auth: user '{username}'")

    print("\n📊 Endpoint Test Results:")
    print("-" * 60)
    results = {}
    for name, path, required in _ENDPOINTS:
        results[name], status = _probe(base_url + path, auth=auth,
                                       verify=config.get("mempool_verify_ssl", True))
        print(f"  {name + (' [required]' if required else ''):<38} {status}")
    _print_analysis(results)


if __name__ == "__main__":
    main()
