"""
Block Reward Monitor Module

Monitors Bitcoin addresses for coinbase transactions (block rewards) and maintains
a count of valid blocks found. This integrates with the new BlockRewardCache system
for efficient caching and incremental updates.

"""

import json
import os
import random
import requests
from utils.http_session import http_session
import threading
import time
import traceback
from typing import List, Dict, Any
import urllib3
from requests.auth import HTTPBasicAuth
from urllib.parse import quote, urlsplit
from utils.technical_config import (build_mempool_api_url, build_mempool_proxies,
                                    build_mempool_ws_proxy_kwargs,
                                    mempool_request_timeout)
from utils.tor_recovery import tor_recovery

# Import the new caching system
from lib.block_reward_cache import BlockRewardCache

# Disable SSL warnings for self-signed certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Handle optional websocket dependency
try:
    import websocket
    WEBSOCKET_AVAILABLE = True
except ImportError:
    WEBSOCKET_AVAILABLE = False
    print("⚠️ websocket-client not installed. Block monitoring will work but without real-time updates.")
    print("📦 To install: pip install websocket-client")


class BlockRewardMonitor:
    """Monitors BTC addresses for block rewards and tracks valid blocks count."""
    
    def __init__(self, config_manager=None, image_generation_callback=None, new_block_notification_callback=None):
        """
        Initialize block reward monitor with new caching system.
        
        Args:
            config_manager: ConfigManager instance for getting monitored addresses
            image_generation_callback: Optional callback to trigger image generation on new blocks
            new_block_notification_callback: Optional callback to notify web clients about new blocks
        """
        self.config_manager = config_manager
        self.image_generation_callback = image_generation_callback
        self.new_block_notification_callback = new_block_notification_callback
        self.valid_blocks_file = "valid_blocks_count.json"  # Legacy file for compatibility
        self.monitored_addresses = set()
        self.valid_blocks_count = 0
        self.blocks_by_address = {}  # Track found blocks per address
        self.ws = None
        self._ws_opened_at = None  # When the current connection opened; drives the backoff reset
        # Set when this connection was dropped on purpose, so the loop retries
        # at once rather than serving out a backoff meant for a failing host.
        self._reconnect_now = False
        # Called after every connection opens, to ask whether the chain moved
        # while it was down. Assigned by the app, which owns the answer.
        self.on_reconnect = None
        # Wallet addresses this connection asks the server to push activity
        # for, and who to tell when it does. Only ever populated for an
        # instance the user has confirmed is their own - see
        # _wallet_tracking_addresses() for why.
        self._tracked_wallet_addresses = []
        self.on_wallet_activity = None
        tor_recovery.on_rotation(self._on_circuit_rotated)
        self.monitoring_thread = None
        self.running = False
        
        # Initialize new caching system
        self.cache = BlockRewardCache(config_manager)
        
        # Load existing count and migrate to new system if needed
        self._load_and_migrate_legacy_data()
        
        # Update addresses from config (this will also clean up legacy data)
        self._update_monitored_addresses()
        
        # Debug: Check if image generation callback is set
        if not self.image_generation_callback:
        # if self.image_generation_callback:
        #    print("✅ Block monitor: Image generation callback is SET - will trigger image updates on new blocks")
        # else:
            print("⚠️ Block monitor: No image generation callback - only monitoring block rewards")
        
        # Log mempool configuration
        base_url = self._get_mempool_base_url()
        ws_url = self._get_mempool_ws_url()
        # API endpoint already logged in mempaper_app._init_api_clients
        # print(f"🌐 Block monitor using mempool API: {base_url}")
        # Neither the URL nor the host is logged: it can carry basic-auth
        # credentials (wss://user:pass@host/...), and which mempool instance a
        # node talks to is itself identifying. The configured endpoint is
        # visible in the config UI when it is actually needed.
        print(f"📶 Block monitor WebSocket configured ({urlsplit(ws_url).scheme or 'ws'})")
    
    def _load_and_migrate_legacy_data(self):
        """Load legacy data and migrate to new caching system if needed."""
        try:
            if os.path.exists(self.valid_blocks_file):
                with open(self.valid_blocks_file, 'r') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        self.valid_blocks_count = data.get("valid_blocks", 0)
                        self.blocks_by_address = data.get("blocks_by_address", {})
                    else:
                        print(f"⚠️ Unexpected legacy data type: {type(data)} value={data}")
                        self.valid_blocks_count = 0
                        self.blocks_by_address = {}
                    
                    print(f"💾 Loaded legacy valid blocks count: {self.valid_blocks_count}")
                    if self.blocks_by_address:
                        # Crop addresses for privacy in logs
                        cropped_blocks = {self.cache._crop_address_for_log(addr): count 
                                         for addr, count in self.blocks_by_address.items()}
                        print(f"👁️ Legacy per-address blocks: {cropped_blocks}")
                    
                    # Note: Legacy data is kept for backward compatibility
                    # New system uses BlockRewardCache for more detailed tracking
                    
        except Exception as e:
            print(f"⚠️ Error loading legacy valid blocks count: {e}")
            self.valid_blocks_count = 0
            self.blocks_by_address = {}
    
    def _get_mempool_proxies(self):
        """Proxy dict for mempool REST calls, or None when Tor routing is off."""
        if not self.config_manager:
            return None
        return build_mempool_proxies(self.config_manager.get_current_config())

    def _mempool_timeout(self, base):
        """Timeout for one REST call, widened when it routes over Tor."""
        return mempool_request_timeout(base, self._get_mempool_proxies())

    def _get_mempool_base_url(self) -> str:
        """Get mempool API base URL from configuration."""
        if self.config_manager:
            config = self.config_manager.get_current_config()
            mempool_host = config.get("mempool_host", "127.0.0.1") if isinstance(config, dict) else "127.0.0.1"
            mempool_rest_port = config.get("mempool_rest_port") if isinstance(config, dict) else None
            mempool_use_https = config.get("mempool_use_https", False) if isinstance(config, dict) else False
            
            if not mempool_rest_port:
                raise ValueError("❌ Mempool configuration missing. Please configure mempool_rest_port.")
            if not mempool_host:
                raise ValueError("❌ Mempool configuration missing. Please configure mempool_host.")
            
            return build_mempool_api_url(mempool_host, mempool_rest_port, mempool_use_https)
        else:
            raise ValueError("❌ No configuration manager available. Cannot connect to mempool without configuration.")

    def _get_mempool_auth(self):
        """Return HTTP basic auth object for mempool if configured, else None."""
        if not self.config_manager:
            return None
        config = self.config_manager.get_current_config()
        if not isinstance(config, dict):
            return None
        username = str(config.get("mempool_username", "") or "").strip()
        password = str(config.get("mempool_password", "") or "").strip()
        if username and password:
            return HTTPBasicAuth(username, password)
        return None
    
    def _get_mempool_ws_url(self) -> str:
        """Get mempool WebSocket URL from configuration with WSS support."""
        if self.config_manager:
            config = self.config_manager.get_current_config()
            mempool_host = config.get("mempool_host", "127.0.0.1") if isinstance(config, dict) else "127.0.0.1"
            mempool_ws_port = config.get("mempool_ws_port") if isinstance(config, dict) else None
            mempool_ws_path = config.get("mempool_ws_path", "/api/v1/ws") if isinstance(config, dict) else "/api/v1/ws"
            mempool_use_https = config.get("mempool_use_https", False) if isinstance(config, dict) else False
            mempool_username = str(config.get("mempool_username", "") or "").strip() if isinstance(config, dict) else ""
            mempool_password = str(config.get("mempool_password", "") or "").strip() if isinstance(config, dict) else ""
            
            if not mempool_ws_port:
                raise ValueError("❌ Mempool WebSocket configuration missing. Please configure mempool_ws_port.")
            
            if not mempool_host:
                raise ValueError("❌ Mempool configuration missing. Please configure mempool_host.")
            
            # Build WebSocket URL with proper protocol
            protocol = "wss" if mempool_use_https else "ws"
            auth_prefix = ""
            if mempool_username and mempool_password:
                auth_prefix = f"{quote(mempool_username, safe='')}:{quote(mempool_password, safe='')}@"
            
            # Normalize port to string for comparison
            port_str = str(mempool_ws_port) if mempool_ws_port is not None else ""
            
            # Always omit standard ports to avoid 404s with some reverse proxies/load balancers
            # This applies to both domains and IP addresses
            is_standard_port = (mempool_use_https and port_str == "443") or (not mempool_use_https and port_str == "80")
            
            if is_standard_port:
                return f"{protocol}://{auth_prefix}{mempool_host}{mempool_ws_path}"
            else:
                return f"{protocol}://{auth_prefix}{mempool_host}:{mempool_ws_port}{mempool_ws_path}"
        else:
            raise ValueError("❌ No configuration manager available. Cannot connect to mempool WebSocket without configuration.")
    
    def _save_valid_blocks_count(self):
        """Save valid blocks count to file."""
        try:
            data = {
                "valid_blocks": self.valid_blocks_count,
                "blocks_by_address": self.blocks_by_address,
                "last_updated": time.time(),
                "monitored_addresses": list(self.monitored_addresses)
            }
            with open(self.valid_blocks_file, 'w') as f:
                json.dump(data, f, indent=2)
        except Exception as e:
            print(f"⚠️ Error saving valid blocks count: {e}")
    
    def _update_monitored_addresses(self):
        """Update monitored addresses from config and sync with cache system."""
        if self.config_manager:
            config = self.config_manager.get_current_config()
            
            # Get addresses from block reward monitoring table
            monitored_addresses = []

            block_reward_table = config.get("block_reward_addresses_table", []) if isinstance(config, dict) else []
            for entry in block_reward_table:
                if isinstance(entry, dict) and "address" in entry:
                    monitored_addresses.append(entry["address"])
            
            # Remove duplicates
            monitored_addresses = list(set(monitored_addresses))
            
            self.monitored_addresses = set(monitored_addresses)
            if len(self.monitored_addresses) > 0:
                print(f"👁️ Monitoring {len(self.monitored_addresses)} addresses for block rewards")
            
            # Clean up legacy blocks_by_address data for addresses no longer monitored
            if hasattr(self, 'blocks_by_address') and self.blocks_by_address:
                current_legacy_addresses = set(self.blocks_by_address.keys())
                addresses_to_remove = current_legacy_addresses - self.monitored_addresses
                
                if addresses_to_remove:
                    print(f"💾 Cleaning up legacy data for {len(addresses_to_remove)} removed addresses")
                    
                    # Calculate total blocks to subtract before removing addresses
                    removed_count = sum(self.blocks_by_address.get(addr, 0) for addr in addresses_to_remove)
                    
                    for addr in addresses_to_remove:
                        # Privacy log the removal
                        cropped_addr = self.cache._crop_address_for_log(addr) if hasattr(self.cache, '_crop_address_for_log') else addr[:6] + '...' + addr[-6:]
                        print(f"💾 Removing legacy data for address: {cropped_addr}")
                        del self.blocks_by_address[addr]
                    
                    # Update valid_blocks_count by subtracting removed address counts
                    self.valid_blocks_count = max(0, self.valid_blocks_count - removed_count)
                    
                    # Save the cleaned legacy data
                    self._save_valid_blocks_count()
            
            # Update cache system with new addresses
            if monitored_addresses:
                print(f"💾 Updating cache system with {len(monitored_addresses)} addresses")
                self.cache.update_monitored_addresses(monitored_addresses)
            else:
                # Clean up cache system if no addresses to monitor (silent when wallet monitoring disabled)
                self.cache.update_monitored_addresses([])
    
    def get_valid_blocks_count(self) -> int:
        """Get current valid blocks count (legacy method for compatibility)."""
        return self.valid_blocks_count
    
    def get_coinbase_count(self, address: str) -> int:
        """
        Get coinbase transaction count for a specific address using the cache system.
        
        Args:
            address: Bitcoin address to check
            
        Returns:
            Number of coinbase transactions found for this address
        """
        return self.cache.get_coinbase_count(address)
    
    def increment_valid_blocks(self, block_hash: str, txid: str, address: str, value_sats: int):
        """
        Increment valid blocks count and log the finding.
        
        Args:
            block_hash: Hash of the block containing the reward
            txid: Transaction ID of the coinbase transaction
            address: Address that received the reward
            value_sats: Value in satoshis
        """
        # Legacy tracking for backward compatibility
        self.valid_blocks_count += 1
        
        # Track per-address count (legacy)
        if address in self.blocks_by_address:
            self.blocks_by_address[address] += 1
        else:
            self.blocks_by_address[address] = 1
        
        # Save legacy data
        self._save_valid_blocks_count()
        
        # Extract block height for logging purposes
        block_height = None
        try:
            base_url = self._get_mempool_base_url()
            response = http_session().get(f"{base_url}/block/{block_hash}", timeout=self._mempool_timeout(5), verify=False,
                                    proxies=self._get_mempool_proxies())
            if response.ok:
                block_data = response.json()
                if isinstance(block_data, dict):
                    block_height = block_data.get('height')
                else:
                    print(f"⚠️ Unexpected block_data type: {type(block_data)} value={block_data}")
                    block_height = None
        except Exception as e:
            print(f"⚠️ Could not get block height for {block_hash}: {e}")
        
        btc_value = value_sats / 1e8
        cropped_address = self.cache._crop_address_for_log(address)
        print(f"👁️ BLOCK REWARD FOUND! Block: {block_hash[:16]}... -> {cropped_address}: {btc_value:.8f} BTC")
        print(f"👁️ Total valid blocks found: {self.valid_blocks_count}")
        print(f"👁️ Blocks for {cropped_address}: {self.blocks_by_address[address]}")
        if block_height:
            print(f"👁️ Block height: {block_height}")
    
    def sync_cache_to_current(self) -> bool:
        """
        Sync all monitored addresses in cache to current blockchain height.
        This should be called on startup to catch up on any missed blocks.
        
        Returns:
            True if sync completed successfully
        """
        return self.cache.sync_all_addresses()
    
    def check_coinbase_for_addresses(self, tx: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Check if coinbase transaction pays to any monitored addresses.
        
        Args:
            tx: Transaction data from mempool API
            
        Returns:
            List of found payouts
        """
        found = []
        vout_list = tx.get('vout', []) if isinstance(tx, dict) else []
        for vout in vout_list:
            addr = vout.get('scriptpubkey_address') if isinstance(vout, dict) else None
            if addr in self.monitored_addresses:
                found.append({
                    'address': addr,
                    'value_sats': vout['value'],
                    'txid': tx['txid'],
                    'block_height': tx.get('status', {}).get('block_height') if isinstance(tx, dict) and isinstance(tx.get('status', {}), dict) else None
                })
        return found
    
    def fetch_coinbase_tx(self, block_hash: str) -> Dict[str, Any]:
        """Fetch and return the coinbase transaction details from a block."""
        try:
            BASE_URL = self._get_mempool_base_url()
            mempool_auth = self._get_mempool_auth()
            auth_mode = "basic" if mempool_auth else "none"
            
            # Try different endpoints - some mempool instances have different API structures
            endpoints_to_try = [
                f"{BASE_URL}/block/{block_hash}/txids",
                f"{BASE_URL}/block/{block_hash}/transactions",
                f"{BASE_URL}/block/{block_hash}/txs"
            ]
            
            txids = None
            for endpoint in endpoints_to_try:
                try:
                    print(f"👁️ Trying endpoint: {endpoint} (auth={auth_mode})")
                    # Use verify=False for self-signed HTTPS certificates
                    txids_resp = http_session().get(endpoint, timeout=self._mempool_timeout(10), verify=False, auth=mempool_auth,
                                               proxies=self._get_mempool_proxies())
                    txids_resp.raise_for_status()
                    txids = txids_resp.json()
                    print(f"✅ Successfully got txids from: {endpoint} (auth={auth_mode})")
                    break
                except requests.exceptions.HTTPError as e:
                    if e.response.status_code == 404:
                        print(f"⚠️ Endpoint not found: {endpoint}")
                        continue
                    else:
                        print(f"⚠️ HTTP error for {endpoint}: {e}")
                        continue
                except Exception as e:
                    print(f"⚠️ Error with endpoint {endpoint}: {e}")
                    continue
            
            if not txids:
                print(f"⚠️ Could not fetch transaction IDs for block {block_hash} from any endpoint")
                return {}
            
            # Handle different response formats
            if isinstance(txids, list):
                transaction_ids = txids
            elif isinstance(txids, dict) and 'txids' in txids:
                transaction_ids = txids['txids']
            elif isinstance(txids, dict) and 'transactions' in txids:
                transaction_ids = txids['transactions']
            else:
                print(f"⚠️ Unexpected txids format: {type(txids)}")
                return {}
            
            if not transaction_ids:
                print(f"⚠️ No transactions found in block {block_hash}")
                return {}
            
            # First transaction is always coinbase
            coinbase_txid = transaction_ids[0]
            
            # Get coinbase transaction details
            tx_resp = http_session().get(f"{BASE_URL}/tx/{coinbase_txid}", timeout=self._mempool_timeout(10), verify=False, auth=mempool_auth,
                               proxies=self._get_mempool_proxies())
            tx_resp.raise_for_status()
            
            return tx_resp.json()
            
        except Exception as e:
            print(f"⚠️ Error fetching coinbase transaction for block {block_hash}: {e}")
            return {}
    
    def start_monitoring(self):
        """Start WebSocket monitoring for new blocks (always connects, even if no reward addresses)."""
        if not WEBSOCKET_AVAILABLE:
            print("⚠️ WebSocket monitoring unavailable (websocket-client not installed)")
            print("💾 Block rewards will still be counted manually, but not in real-time")
            return

        if self.running:
            print("⚙️ Block monitoring already running")
            return

        # Always connect to WebSocket for block notifications
        self.running = True
        self.monitoring_thread = threading.Thread(target=self._monitor_blocks, daemon=True)
        self.monitoring_thread.start()
        print(f"📶 Block monitoring started (WebSocket will notify on every new block)")

        # Startup catch-up: check current block height and process missed blocks
        try:
            base_url = self._get_mempool_base_url()
            resp = http_session().get(f"{base_url}/blocks/tip", timeout=self._mempool_timeout(10), verify=False,
                                proxies=self._get_mempool_proxies())
            if resp.ok:
                tip_data = resp.json()
                current_height = tip_data.get("height") if isinstance(tip_data, dict) else None
                last_cached_height = self.cache.get_last_cached_block_height() if hasattr(self.cache, "get_last_cached_block_height") else None
                if last_cached_height and current_height and current_height > last_cached_height:
                    print(f"⚙️ Missed blocks detected: {last_cached_height} → {current_height}. Generating images for missed blocks...")
                    for h in range(last_cached_height + 1, current_height + 1):
                        # Fetch block hash for height
                        block_resp = http_session().get(f"{base_url}/block-height/{h}", timeout=self._mempool_timeout(10), verify=False,
                                                     proxies=self._get_mempool_proxies())
                        if block_resp.ok:
                            block_json = block_resp.json()
                            block_hash = None
                            # Fix: Handle both dict and list responses robustly
                            if isinstance(block_json, dict):
                                block_hash = block_json.get("blockHash")
                            elif isinstance(block_json, list):
                                # Some APIs return a list of dicts
                                for item in block_json:
                                    if isinstance(item, dict) and "blockHash" in item:
                                        block_hash = item["blockHash"]
                                        break
                                if not block_hash:
                                    print(f"⚠️ Unexpected block_json list format for height {h}: {block_json}")
                            else:
                                print(f"⚠️ Unexpected block_json type for height {h}: {type(block_json)}")
                            if block_hash and self.image_generation_callback:
                                print(f"⚙️ Generating image for missed block {h}")
                                try:
                                    self.image_generation_callback(h, block_hash)
                                except Exception as e:
                                    print(f"❌ Failed to generate image for missed block {h}: {e}")
                            elif not block_hash:
                                print(f"⚠️ Could not extract block hash for missed block {h} (block_json={block_json})")
                        else:
                            print(f"⚠️ Could not fetch block hash for height {h}")
                else:
                    print("✅ Block reward cache is up to date.")
        except Exception as e:
            print(f"⚠️ Error during startup catch-up for missed blocks: {e}")
    
    def stop_monitoring(self):
        """Stop WebSocket monitoring."""
        self.running = False
        if self.ws:
            self.ws.close()
        print("🛑 Stopped block reward monitoring")
    
    # Backoff between reconnection attempts, in seconds. The first retry stays
    # quick because most drops are a single lost connection that comes straight
    # back; a run of failures is a transport problem that more attempts cannot
    # fix, and on a single-core Pi each attempt is CPU that tor needs to build
    # the very circuit being waited on. Retrying every 30 s through a Tor
    # outage actively slowed recovery.
    RECONNECT_DELAYS = (30, 60, 120, 300)

    # Used instead of the ladder when the previous connection was healthy or was
    # closed deliberately. Not zero: a server that hangs up the instant it
    # accepts would otherwise be reconnected to in a tight loop.
    RECONNECT_IMMEDIATE = 2

    # How long a connection has to survive before the backoff resets. A socket
    # that opens and dies immediately is still a failure, so resetting on open
    # would turn the ceiling back into a 30 s loop.
    RECONNECT_RESET_AFTER = 60

    def _on_circuit_rotated(self, generation):
        """Drop the connection when the circuit beneath it is replaced.

        run_forever() is blocked on a read and the proxy credentials it was
        given are fixed for the life of the connection, so a rotation reaches
        the next connection and never this one. Closing here is what turns a
        rotation into something the block feed actually benefits from: without
        it the socket stays on the path just declared bad, and if that path
        still answers pings the wait is not bounded by anything at all.
        """
        ws = self.ws
        if ws is None or not self.running:
            return
        self._reconnect_now = True
        print("🧅 Circuit rotated — dropping the block WebSocket to rebuild it")
        try:
            ws.close()
        except Exception as e:
            print(f"⚠️ Could not close the block WebSocket after rotation: {e}")

    def _reconnect_delay(self, consecutive_failures):
        """Next backoff step, jittered.

        Jitter keeps a fleet of devices that lost the same uplink from
        retrying in lockstep, and keeps this device's own retries from
        landing on the same moment as its block rendering every time.
        """
        base = self.RECONNECT_DELAYS[min(consecutive_failures,
                                         len(self.RECONNECT_DELAYS) - 1)]
        return round(base * random.uniform(0.8, 1.2))

    def _monitor_blocks(self):
        """WebSocket monitoring loop."""
        if not WEBSOCKET_AVAILABLE:
            return

        heartbeat_count = 0
        consecutive_failures = 0
        from utils import network_gate
        while self.running:
            if network_gate.is_offline():
                # No uplink: a connection attempt can only fail, and over Tor
                # it fails slowly. Check again shortly; not a failure.
                time.sleep(10)
                continue
            self._ws_opened_at = None
            _proxy_kwargs = {}
            try:
                if not self.config_manager:
                     # This should not happen if initialized correctly
                    mempool_verify_ssl = True
                else:
                    config = self.config_manager.get_current_config()
                    mempool_verify_ssl = config.get("mempool_verify_ssl", True)

                ws_url = self._get_mempool_ws_url()
                # print(f"🟢 [HEARTBEAT] Block monitor thread alive, connecting to WebSocket: {ws_url} (count={heartbeat_count})")
                heartbeat_count += 1
                
                # Custom headers to ensure proper handshake
                # headers = {
                #     "User-Agent": "mempaper/2.0",
                #     "Upgrade": "websocket",
                #     "Connection": "Upgrade"
                # }

                self.ws = websocket.WebSocketApp(
                    ws_url,
                    # header=headers,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close
                )
                
                # Configure SSL with explicit SNI support
                import ssl
                if mempool_verify_ssl:
                    # Explicitly set server_hostname for correct SNI (Server Name Indication)
                    # This fixes 404s on servers hosting multiple vhosts or behind reverse proxies
                    # that rely on SNI to route traffic to the correct backend.
                    # We also use the host from config (mempool_host) not the URL which might omit port.
                    mempool_host = self.config_manager.get_current_config().get("mempool_host", "")
                    sslopt = {
                        "cert_reqs": ssl.CERT_REQUIRED, 
                        "check_hostname": True, 
                        "server_hostname": mempool_host
                    }
                else:
                     sslopt = {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
                
                # Run forever with keepalive ping/pong to prevent idle timeouts
                # ping_interval: Send ping every 30s to keep connection alive (prevents 5min timeout)
                # ping_timeout: Wait 10s for pong response before considering connection dead
                # Route over Tor when configured; empty dict otherwise.
                _proxy_kwargs = build_mempool_ws_proxy_kwargs(
                    self.config_manager.get_current_config() if self.config_manager else None
                )
                self.ws.run_forever(
                    sslopt=sslopt,
                    ping_interval=30,  # Send ping every 30 seconds
                    ping_timeout=10,   # Wait 10 seconds for pong response
                    **_proxy_kwargs
                )
            except Exception as e:
                print(f"⚠️ WebSocket error: {e}")

            # A connection that never opened is a transport failure, and this
            # is the loop that notices it first — the REST calls only run on
            # their own schedule. Reported over Tor so the recovery ladder can
            # act on a wedged circuit instead of retrying it forever.
            if self._ws_opened_at is None:
                tor_recovery.record_failure("block WebSocket", bool(_proxy_kwargs))

            # A connection that held is not a failure, whatever ended it.
            was_healthy = bool(
                self._ws_opened_at
                and time.time() - self._ws_opened_at >= self.RECONNECT_RESET_AFTER)
            if was_healthy:
                consecutive_failures = 0

            # run_forever() returns normally on an ordinary connection failure
            # (DNS error, refused connection) — it doesn't raise, it just calls
            # _on_error/_on_close and returns. Without this delay outside the
            # except block, a sustained outage (e.g. the whole onboarding
            # window before WiFi is configured) turns this into a tight loop
            # doing a fresh synchronous DNS lookup hundreds of times a minute,
            # starving the single CPU core other startup threads need.
            if self.running:
                # Two cases deserve the next attempt straight away rather than a
                # delay sized for a host that is failing. A connection dropped on
                # purpose - a rotation - is not evidence of anything being wrong,
                # and the whole point of dropping it was to get onto the new
                # circuit now. A connection that ran healthily and then ended is
                # a single lost socket far more often than a broken transport,
                # and the first retry is the one most likely to succeed. Neither
                # can loop hotly: a reconnect that fails to open leaves
                # _ws_opened_at unset, so the next pass takes the ladder.
                deliberate = self._reconnect_now
                self._reconnect_now = False
                if deliberate or was_healthy:
                    delay = self.RECONNECT_IMMEDIATE
                    consecutive_failures = 0
                else:
                    delay = self._reconnect_delay(consecutive_failures)
                    consecutive_failures += 1
                print(f"⚙️ Reconnecting in {delay} seconds...")
                time.sleep(delay)
    
    def set_tracked_wallet_addresses(self, addresses):
        """Replace the wallet addresses this connection follows."""
        new = [a for a in dict.fromkeys(addresses or []) if a]
        if new == self._tracked_wallet_addresses:
            return
        self._tracked_wallet_addresses = new
        if self.ws:
            try:
                self._send_wallet_tracking(self.ws)
            except Exception as e:
                print(f"⚠️ Could not update tracked addresses: {e}")

    def _wallet_tracking_addresses(self):
        """The addresses to ask the server to push activity for.

        Empty for any instance the user has not confirmed is their own, and
        deliberately so. Tracking names every address of a wallet in a single
        message on a single socket, which is the most concentrated form of the
        very disclosure the paced lookups exist to avoid - and nothing can
        spread it out, because it is one connection by construction. On
        somebody else's server the balance is polled instead, slower.
        """
        config = self.config_manager.get_current_config() if self.config_manager else {}
        if not config.get("mempool_is_private", False):
            return []
        limit = int(config.get("mempool_max_tracked_addresses", 100) or 100)
        return self._tracked_wallet_addresses[:max(0, limit)]

    def _send_wallet_tracking(self, ws):
        """Subscribe to wallet address activity, where that is allowed."""
        addresses = self._wallet_tracking_addresses()
        if not addresses:
            return
        ws.send(json.dumps({"track-addresses": addresses}))
        print(f"👛 Following {len(addresses)} wallet "
              f"{'address' if len(addresses) == 1 else 'addresses'} on this connection")
        total = len(self._tracked_wallet_addresses)
        if total > len(addresses):
            print(f"   ⚠️ {total - len(addresses)} more are watched by polling only - "
                  f"raise mempool_max_tracked_addresses, and MAX_TRACKED_ADDRESSES "
                  f"on the instance, to follow them all")

    def _on_open(self, ws):
        """WebSocket connection opened."""
        self._ws_opened_at = time.time()
        # Reaching the host is the only thing the ladder tracks, so an open
        # socket clears an outage even if no block arrives for ten minutes.
        tor_recovery.record_success()
        ws.send(json.dumps({"action": "want", "data": ["blocks"]}))

        # A subscription lasts only as long as the connection, so it is renewed
        # on every open rather than once at startup.
        try:
            self._send_wallet_tracking(ws)
        except Exception as e:
            print(f"⚠️ Could not subscribe to wallet addresses: {e}")

        # A subscription delivers what happens next, not what already happened.
        # A block found while the socket was down is simply never sent, so the
        # device would show a height the chain has moved past until the block
        # after it arrives - ten minutes on average, and unbounded when blocks
        # are slow. Ask the chain directly instead, once per connection.
        #
        # On its own thread because this one is the reader: a REST call here
        # blocks every message behind it, and over Tor that call can take a
        # circuit build to complete.
        callback = self.on_reconnect
        if callback:
            threading.Thread(target=self._run_reconnect_catch_up,
                             args=(callback,), daemon=True).start()

    def _run_reconnect_catch_up(self, callback):
        """Run the app's catch-up, without letting it disturb the connection."""
        try:
            callback()
        except Exception as e:
            print(f"⚠️ Reconnect catch-up failed: {e}")
    
    # Fields a tracked-address subscription arrives under. The single-address
    # and multi-address subscriptions report under different names, and the
    # server decides which it sends, so all of them are accepted.
    _WALLET_ACTIVITY_FIELDS = ("address-transactions", "block-transactions",
                               "multi-address-transactions")

    def _handle_wallet_activity(self, data):
        """Act on a tracked address being paid or spent from.

        True when the message was wallet activity, so the caller knows it has
        been dealt with.
        """
        present = [f for f in self._WALLET_ACTIVITY_FIELDS if data.get(f)]
        if not present:
            return False

        # The payloads differ in shape between the subscriptions, so the count
        # is only for the log - what matters is that something moved.
        moved = 0
        for field in present:
            payload = data.get(field)
            if isinstance(payload, list):
                moved += len(payload)
            elif isinstance(payload, dict):
                moved += sum(len(v) for v in payload.values() if isinstance(v, list))
        confirmed = "block-transactions" in present
        print(f"👛 Wallet activity: {moved or 'some'} "
              f"{'confirmed' if confirmed else 'unconfirmed'} "
              f"{'transaction' if moved == 1 else 'transactions'}")

        callback = self.on_wallet_activity
        if callback:
            # On its own thread: this one is the reader, and refreshing a
            # balance makes REST calls that would hold every later message
            # behind them.
            threading.Thread(target=self._run_wallet_activity,
                             args=(callback, confirmed), daemon=True).start()
        return True

    def _run_wallet_activity(self, callback, confirmed):
        """Run the app's wallet refresh without disturbing the connection."""
        try:
            callback(confirmed)
        except Exception as e:
            print(f"⚠️ Wallet activity handler failed: {e}")

    def _on_message(self, ws, message):
        """Handle WebSocket message."""
        try:
            data = json.loads(message)
            if self._handle_wallet_activity(data):
                return
            if data.get("block"):
                block_hash = data["block"]["id"]
                block_height = data["block"].get("height")
                # Format block height with thousand separators for better readability
                if block_height:
                    formatted_height = f"{block_height:,}".replace(",", ".")
                    print(f"👁️ New block: {formatted_height}")
                else:
                    print(f"👁️ New block: {block_hash[:16]}... (height unknown)")
                
                # Update cache for every block (not just blocks with rewards)
                # This ensures global_sync_height stays current even when no rewards are found
                if block_height:
                    self.cache.update_for_new_block(block_hash, block_height)
                
                if self.new_block_notification_callback and block_height:
                    try:
                        self.new_block_notification_callback(block_height, block_hash)
                    except Exception as e:
                        print(f"⚠️ Failed to send block notification: {e}")
                if self.image_generation_callback and block_height:
                    try:
                        self.image_generation_callback(block_height, block_hash)
                    except Exception as e:
                        print(f"❌ Failed to trigger image generation for block {block_height}: {e}")
                        traceback.print_exc()
                
                # 🚀 OPTIMIZATION: Move coinbase check to background thread to avoid blocking WebSocket handler
                # This allows immediate processing of next block while checking for block rewards
                def check_block_rewards():
                    try:
                        time.sleep(2)  # Brief delay for block to propagate
                        coinbase_tx = self._fetch_coinbase_with_retry(block_hash)
                        if coinbase_tx:
                            payouts = self.check_coinbase_for_addresses(coinbase_tx)
                            for payout in payouts:
                                self.increment_valid_blocks(
                                    block_hash, 
                                    payout['txid'], 
                                    payout['address'], 
                                    payout['value_sats']
                                )
                    except Exception as e:
                        print(f"⚠️ Error checking block rewards in background: {e}")
                
                # Run block reward check in background (only if monitoring addresses)
                if self.monitored_addresses:
                    threading.Thread(target=check_block_rewards, daemon=True).start()
        except Exception as e:
            print(f"⚠️ Error processing WebSocket message: {e}")
            traceback.print_exc()
    
    def _fetch_coinbase_with_retry(self, block_hash: str, max_retries: int = 3) -> Dict[str, Any]:
        """Fetch coinbase transaction with retry logic for newly mined blocks."""
        for attempt in range(max_retries):
            try:
                coinbase_tx = self.fetch_coinbase_tx(block_hash)
                if coinbase_tx:
                    return coinbase_tx
                else:
                    print(f"⚙️ Attempt {attempt + 1}/{max_retries}: Block {block_hash[:16]}... not ready yet, waiting...")
                    time.sleep(5)  # Wait longer between retries
            except Exception as e:
                print(f"⚙️ Attempt {attempt + 1}/{max_retries} failed: {e}")
                time.sleep(5)
        
        print(f"⚠️ Failed to fetch coinbase transaction for block {block_hash[:16]}... after {max_retries} attempts")
        return {}
    
    def _on_error(self, ws, error):
        """Handle WebSocket error."""
        print(f"⚠️ WebSocket error: {error}")
    
    def _on_close(self, ws, close_status_code, close_msg):
        """Handle WebSocket close."""
        print("📶 WebSocket connection closed")
        if self.running:
            print("⚙️ Will attempt to reconnect...")


# Global instance for use in the main application
block_monitor = None

def initialize_block_monitor(config_manager, image_generation_callback=None, new_block_notification_callback=None):
    """Initialize the global block monitor instance."""
    global block_monitor
    block_monitor = BlockRewardMonitor(config_manager, image_generation_callback, new_block_notification_callback)
    return block_monitor

def get_block_monitor():
    """Get the global block monitor instance."""
    return block_monitor
