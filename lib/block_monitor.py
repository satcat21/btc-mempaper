"""
Block monitor

Holds the WebSocket that announces new blocks, and counts the blocks whose
coinbase paid one of the configured addresses.
"""

import json
import os
import random
import ssl
import threading
import time
import traceback
from typing import Any, Dict, List
from urllib.parse import quote

from lib.block_reward_cache import BlockRewardCache
from lib.mempool_api import MempoolAPI
from utils import network_gate
from utils.technical_config import build_mempool_ws_proxy_kwargs
from utils.tor_recovery import tor_recovery

try:
    import websocket
    WEBSOCKET_AVAILABLE = True
except ImportError:
    WEBSOCKET_AVAILABLE = False
    print("⚠️ websocket-client not installed. Block monitoring will work but without real-time updates.")
    print("📦 To install: pip install websocket-client")


class BlockRewardMonitor:
    """Monitors BTC addresses for block rewards and tracks valid blocks count."""
    
    def __init__(self, config_manager, image_generation_callback=None, new_block_notification_callback=None):
        """
        Args:
            config_manager: ConfigManager instance for getting monitored addresses
            image_generation_callback: Optional callback to trigger image generation on new blocks
            new_block_notification_callback: Optional callback to notify web clients about new blocks
        """
        self.config_manager = config_manager
        self.image_generation_callback = image_generation_callback
        self.new_block_notification_callback = new_block_notification_callback
        self.valid_blocks_file = "valid_blocks_count.json"
        self.monitored_addresses = set()
        self.valid_blocks_count = 0
        self.blocks_by_address = {}
        self.ws = None
        self._ws_opened_at = None  # When the current connection opened; drives the backoff reset
        # Set when this connection was dropped on purpose, so the loop retries
        # at once rather than serving out a backoff meant for a failing host.
        self._reconnect_now = False
        # Called after every connection opens, to ask whether the chain moved
        # while it was down. Assigned by the app, which owns the answer.
        self.on_reconnect = None
        # Called when a block paid a monitored address.
        self.on_reward_found = None
        # Wallet addresses this connection asks the server to push activity
        # for, and who to tell when it does. Only ever populated for an
        # instance the user has confirmed is their own - see
        # _wallet_tracking_addresses() for why.
        self._tracked_wallet_addresses = []
        self.on_wallet_activity = None
        tor_recovery.on_rotation(self._on_circuit_rotated)
        self.monitoring_thread = None
        self.running = False

        self.cache = BlockRewardCache(config_manager)
        self._load_valid_blocks()
        self._update_monitored_addresses()

    def _config(self) -> Dict[str, Any]:
        return self.config_manager.get_current_config()

    def _load_valid_blocks(self):
        """Load the count shown in the Bitaxe block."""
        if not os.path.exists(self.valid_blocks_file):
            return
        try:
            with open(self.valid_blocks_file, 'r') as f:
                data = json.load(f)
            self.valid_blocks_count = data.get("valid_blocks", 0)
            self.blocks_by_address = data.get("blocks_by_address", {})
        except Exception as e:
            print(f"⚠️ Error loading valid blocks count: {e}")
            return
        print(f"💾 Loaded valid blocks count: {self.valid_blocks_count}")

    def _ws_url(self, config) -> str:
        """The WebSocket address. It can carry credentials, so it is never logged."""
        host = config.get("mempool_host", "127.0.0.1")
        port = str(config.get("mempool_ws_port") or "")
        path = config.get("mempool_ws_path", "/api/v1/ws")
        secure = config.get("mempool_use_https", False)
        username = str(config.get("mempool_username") or "").strip()
        password = str(config.get("mempool_password") or "").strip()
        if not host or not port:
            raise ValueError("Mempool configuration missing. Please configure mempool_host and mempool_ws_port.")

        auth = f"{quote(username, safe='')}:{quote(password, safe='')}@" if username and password else ""
        # Some reverse proxies answer 404 when the default port is spelled out.
        suffix = "" if port == ("443" if secure else "80") else f":{port}"
        return f"{'wss' if secure else 'ws'}://{auth}{host}{suffix}{path}"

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
        """Take over the configured addresses, and forget the counts of removed ones."""
        table = self._config().get("block_reward_addresses_table") or []
        self.monitored_addresses = {entry["address"] for entry in table
                                    if isinstance(entry, dict) and "address" in entry}
        if self.monitored_addresses:
            print(f"👁️ Monitoring {len(self.monitored_addresses)} addresses for block rewards")

        removed = self.blocks_by_address.keys() - self.monitored_addresses
        if removed:
            print(f"💾 Removing the block counts of {len(removed)} addresses")
            self.valid_blocks_count = max(
                0, self.valid_blocks_count - sum(self.blocks_by_address.pop(a) for a in removed))
            self._save_valid_blocks_count()

        self.cache.update_monitored_addresses(list(self.monitored_addresses))

    def get_valid_blocks_count(self) -> int:
        """Blocks found since monitoring began, for the Bitaxe block."""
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
    
    def _count_valid_block(self, block_hash: str, payout: Dict[str, Any]):
        """Add one reward to the count, and log it."""
        address = payout['address']
        self.valid_blocks_count += 1
        self.blocks_by_address[address] = self.blocks_by_address.get(address, 0) + 1
        self._save_valid_blocks_count()

        name = self.cache._crop_address_for_log(address)
        print(f"👁️ BLOCK REWARD FOUND! Block: {block_hash[:16]}... -> {name}: "
              f"{payout['value_sats'] / 1e8:.8f} BTC")
        print(f"👁️ Blocks for {name}: {self.blocks_by_address[address]}, "
              f"total: {self.valid_blocks_count}")

    def sync_cache_to_current(self) -> bool:
        """
        Sync all monitored addresses in cache to current blockchain height.
        This should be called on startup to catch up on any missed blocks.
        
        Returns:
            True if sync completed successfully
        """
        return self.cache.sync_all_addresses()
    
    def _monitored_payouts(self, tx: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The outputs of a coinbase transaction that pay a monitored address."""
        return [{'address': vout['scriptpubkey_address'], 'value_sats': vout.get('value', 0)}
                for vout in tx.get('vout', [])
                if vout.get('scriptpubkey_address') in self.monitored_addresses]

    def start_monitoring(self):
        """Start WebSocket monitoring for new blocks (always connects, even if no reward addresses)."""
        if not WEBSOCKET_AVAILABLE:
            print("⚠️ WebSocket monitoring unavailable (websocket-client not installed)")
            print("💾 Block rewards will still be counted manually, but not in real-time")
            return

        if self.running:
            print("⚙️ Block monitoring already running")
            return

        self.running = True
        self.monitoring_thread = threading.Thread(target=self._monitor_blocks, daemon=True)
        self.monitoring_thread.start()
        print("📶 Block monitoring started (WebSocket will notify on every new block)")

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
        """Keep the WebSocket connected for as long as monitoring runs."""
        consecutive_failures = 0
        while self.running:
            if network_gate.is_offline():
                # No uplink: a connection attempt can only fail, and over Tor
                # it fails slowly. Check again shortly; not a failure.
                time.sleep(10)
                continue

            was_healthy = self._run_connection()
            # Checked here because run_forever() returns normally on an ordinary
            # connection failure. Without a delay a sustained outage becomes a
            # tight loop of DNS lookups that starves the single CPU core.
            if not self.running:
                return
            # A connection dropped on purpose, or one that held and then ended,
            # says nothing about the host. Neither can loop hotly: a reconnect
            # that fails to open takes the ladder on the next pass.
            deliberate, self._reconnect_now = self._reconnect_now, False
            if deliberate or was_healthy:
                delay = self.RECONNECT_IMMEDIATE
                consecutive_failures = 0
            else:
                delay = self._reconnect_delay(consecutive_failures)
                consecutive_failures += 1
            print(f"⚙️ Reconnecting in {delay} seconds...")
            time.sleep(delay)

    def _run_connection(self) -> bool:
        """Connect and read until the connection ends. True if it held for a while."""
        self._ws_opened_at = None
        proxy_kwargs = {}
        try:
            config = self._config()
            self.ws = websocket.WebSocketApp(
                self._ws_url(config),
                on_open=self._on_open,
                on_message=self._on_message,
                on_error=self._on_error,
                on_close=self._on_close
            )
            proxy_kwargs = build_mempool_ws_proxy_kwargs(config)
            # The pings keep proxies from closing a connection that is silent
            # between blocks, and notice when the other end is gone.
            self.ws.run_forever(sslopt=self._ssl_options(config),
                                ping_interval=30, ping_timeout=10, **proxy_kwargs)
        except Exception as e:
            print(f"⚠️ WebSocket error: {e}")

        if self._ws_opened_at is None:
            # A transport failure, and this loop notices it before the REST
            # calls do. Reported so the recovery ladder can act on a wedged
            # Tor circuit instead of retrying it forever.
            tor_recovery.record_failure("block WebSocket", bool(proxy_kwargs))
            return False
        return time.time() - self._ws_opened_at >= self.RECONNECT_RESET_AFTER

    @staticmethod
    def _ssl_options(config):
        if not config.get("mempool_verify_ssl", True):
            return {"cert_reqs": ssl.CERT_NONE, "check_hostname": False}
        # The name is given explicitly for servers that pick the site by SNI.
        return {"cert_reqs": ssl.CERT_REQUIRED, "check_hostname": True,
                "server_hostname": config.get("mempool_host", "")}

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
        config = self._config()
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
            block = data.get("block")
            if block:
                self._on_block(block["id"], block.get("height"))
        except Exception as e:
            print(f"⚠️ Error processing WebSocket message: {e}")
            traceback.print_exc()

    def _on_block(self, block_hash: str, height):
        """Announce a new block, and have its rewards checked meanwhile."""
        if not height:
            print(f"👁️ New block: {block_hash[:16]}... (height unknown)")
            return
        print(f"👁️ New block: {height:,}".replace(",", "."))

        if self.monitored_addresses:
            threading.Thread(target=self._check_block_rewards,
                             args=(block_hash, height), daemon=True).start()
        if self.new_block_notification_callback:
            try:
                self.new_block_notification_callback(height, block_hash)
            except Exception as e:
                print(f"⚠️ Failed to send block notification: {e}")
        if self.image_generation_callback:
            try:
                self.image_generation_callback(height, block_hash)
            except Exception as e:
                print(f"❌ Failed to trigger image generation for block {height}: {e}")
                traceback.print_exc()

    def _check_block_rewards(self, block_hash: str, height: int):
        """Count the block for every monitored address its coinbase pays."""
        try:
            time.sleep(2)  # Brief delay for block to propagate
            coinbase_tx = self._fetch_coinbase_with_retry(block_hash)
            if not coinbase_tx:
                return
            rewards = {}
            for payout in self._monitored_payouts(coinbase_tx):
                rewards[payout['address']] = rewards.get(payout['address'], 0) + 1
                self._count_valid_block(block_hash, payout)
            self.cache.record_block(height, rewards)
            if rewards and self.on_reward_found:
                self.on_reward_found()
        except Exception as e:
            print(f"⚠️ Error checking block rewards in background: {e}")

    def _fetch_coinbase_with_retry(self, block_hash: str, max_retries: int = 3) -> Dict[str, Any]:
        """Fetch a coinbase transaction. A new block can take a moment to be indexed."""
        mempool = MempoolAPI.from_config(self._config())
        for attempt in range(1, max_retries + 1):
            try:
                return mempool.get_coinbase_tx(block_hash)
            except Exception as e:
                print(f"⚙️ Attempt {attempt}/{max_retries} for block {block_hash[:16]}... failed: {e}")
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


block_monitor = None

def initialize_block_monitor(config_manager, image_generation_callback=None, new_block_notification_callback=None):
    """Initialize the global block monitor instance."""
    global block_monitor
    block_monitor = BlockRewardMonitor(config_manager, image_generation_callback, new_block_notification_callback)
    return block_monitor

def get_block_monitor():
    """Get the global block monitor instance."""
    return block_monitor
