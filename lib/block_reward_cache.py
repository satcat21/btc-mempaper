"""
Block Reward Cache System

Implements efficient caching of coinbase transaction counts per address with
incremental updates and recovery capabilities.

Cache Structure:
{
    "addresses": {
        "address1": {
            "total_coinbase_count": 5,
            "synced_height": 850000,
            "last_updated": 1693737600,
            "first_block_found": 840000,
            "latest_block_found": 849500
        }
    },
    "global_sync_height": 850000,
    "cache_version": "1.0",
    "last_full_scan": 1693737600
}
"""

import json
import os
from utils.http_session import http_session
import time
import threading
from utils.technical_config import build_mempool_proxies, mempool_request_timeout
from typing import Dict, List, Optional
import urllib3

# Import unified secure cache
try:
    from managers.unified_secure_cache import get_unified_cache
    UNIFIED_CACHE_AVAILABLE = True
except ImportError:
    UNIFIED_CACHE_AVAILABLE = False
    print("⚠️ Unified secure cache not available, using local cache")

# Disable SSL warnings for self-signed certificates
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class BlockRewardCache:
    """Manages cached coinbase transaction counts with incremental updates."""
    
    def __init__(self, config_manager=None, cache_file="cache/block_reward_cache.json"):
        """
        Initialize block reward cache.
        
        Args:
            config_manager: ConfigManager instance for mempool configuration
            cache_file: Path to cache file (fallback for non-secure mode)
        """
        self.config_manager = config_manager
        self.cache_file = cache_file
        self.cache_lock = threading.RLock()
        self.cache_data = {
            "addresses": {},
            "global_sync_height": 0,
            "cache_version": "1.0",
            "last_full_scan": 0
        }
        
        # Try to use unified secure cache, fallback to individual file
        self.use_secure_cache = UNIFIED_CACHE_AVAILABLE
        if self.use_secure_cache:
            try:
                self.unified_cache = get_unified_cache()
            except Exception as e:
                print(f"⚠️ Failed to initialize secure cache: {e}")
                self.use_secure_cache = False
        
        # Load existing cache
        self._load_cache()
        
        # Only log initialization if there are addresses to monitor
        if len(self.cache_data['addresses']) > 0:
            print(f"🗄️ Block reward cache initialized with {len(self.cache_data['addresses'])} addresses")
            if self.cache_data['global_sync_height'] > 0:
                print(f"💾 Global sync height: {self.cache_data['global_sync_height']}")
    
    def _get_mempool_base_url(self) -> str:
        """Get mempool API base URL with unified host field and HTTPS support."""
        if self.config_manager:
            config = self.config_manager.get_current_config()
            mempool_host = config.get("mempool_host", "127.0.0.1")
            mempool_rest_port = config.get("mempool_rest_port", 4081)
            mempool_use_https = config.get("mempool_use_https", False)
            
            # Build URL with proper protocol
            protocol = "https" if mempool_use_https else "http"
            
            # Don't include port in URL if using standard ports with domain/hostname
            if (mempool_use_https and str(mempool_rest_port) in ["443", "80"]) or \
               (not mempool_use_https and str(mempool_rest_port) in ["80", "443"]):
                return f"{protocol}://{mempool_host}/api"
            else:
                return f"{protocol}://{mempool_host}:{mempool_rest_port}/api"
        
        # Fallback
        return "http://127.0.0.1:4081/api"
    
    def _get_mempool_proxies(self):
        """Proxy dict for mempool calls, or None when Tor routing is off."""
        if not self.config_manager:
            return None
        return build_mempool_proxies(self.config_manager.get_current_config())

    def _mempool_timeout(self, base):
        """Timeout for one REST call, widened when it routes over Tor."""
        return mempool_request_timeout(base, self._get_mempool_proxies())

    def _get_mempool_verify_ssl(self) -> bool:
        """Get SSL verification setting from configuration."""
        if self.config_manager:
            config = self.config_manager.get_current_config()
            return config.get("mempool_verify_ssl", True)
        return True
    
    def _crop_address_for_log(self, address: str) -> str:
        """
        Crop Bitcoin address for privacy in logs.
        Shows first 6 and last 6 characters with ... in between.
        
        Args:
            address: Full Bitcoin address
            
        Returns:
            Cropped address string (e.g., "bc1qwa...y2qpqy")
        """
        if len(address) <= 12:
            return address  # Don't crop if address is too short
        return f"{address[:6]}...{address[-6:]}"
    
    def _load_cache(self):
        """Load cache from secure storage or file."""
        try:
            if self.use_secure_cache:
                # Load from unified secure cache
                cache_data = self.unified_cache.get_cache("block_reward_cache")
                if cache_data and self._validate_cache_structure(cache_data):
                    self.cache_data = cache_data
                else:
                    print(f"📁 No secure cache data, initializing new cache")
                    self._save_cache()
            else:
                # Fallback to individual file
                # Ensure cache directory exists
                cache_dir = os.path.dirname(self.cache_file)
                if cache_dir and not os.path.exists(cache_dir):
                    os.makedirs(cache_dir, exist_ok=True)
                    print(f"📁 Created cache directory: {cache_dir}")
                
                if os.path.exists(self.cache_file):
                    with open(self.cache_file, 'r') as f:
                        loaded_data = json.load(f)
                        
                    # Validate cache structure
                    if self._validate_cache_structure(loaded_data):
                        self.cache_data = loaded_data
                    else:
                        print(f"⚠️ Invalid cache structure, initializing new cache")
                        self._save_cache()
                else:
                    print(f"📁 No existing cache file, creating new one")
                    self._save_cache()
                
        except Exception as e:
            print(f"❌ Error loading cache: {e}")
            # Initialize with default structure on error
            self._save_cache()
    
    def _validate_cache_structure(self, data: Dict) -> bool:
        """Validate cache data structure."""
        required_keys = ["addresses", "global_sync_height", "cache_version"]
        return all(key in data for key in required_keys)
    
    def _save_cache(self):
        """Save cache to secure storage or file."""
        try:
            with self.cache_lock:
                # Add metadata
                self.cache_data["last_updated"] = time.time()
                
                if self.use_secure_cache:
                    # Save to unified secure cache
                    self.unified_cache.set_cache("block_reward_cache", self.cache_data)
                else:
                    # Fallback to individual file
                    # Create backup before saving
                    if os.path.exists(self.cache_file):
                        backup_file = f"{self.cache_file}.backup"
                        import shutil
                        shutil.copy2(self.cache_file, backup_file)
                    
                    # Save cache
                    with open(self.cache_file, 'w') as f:
                        json.dump(self.cache_data, f, indent=2)
                    
        except Exception as e:
            print(f"❌ Error saving cache: {e}")
            # If secure cache fails, try fallback to file
            if self.use_secure_cache:
                print(f"⚙️ Falling back to individual cache file")
                self.use_secure_cache = False
                self._save_cache()
    
    def get_current_block_height(self) -> Optional[int]:
        """Get current blockchain height from mempool API."""
        try:
            base_url = self._get_mempool_base_url()
            verify_ssl = self._get_mempool_verify_ssl()
            response = http_session().get(f"{base_url}/blocks/tip/height", timeout=self._mempool_timeout(10), verify=verify_ssl,
                                    proxies=self._get_mempool_proxies())
            response.raise_for_status()
            return int(response.text.strip())
        except Exception as e:
            print(f"⚠️ Error getting current block height: {e}")
            return None
    
    def get_coinbase_count(self, address: str) -> int:
        """
        Get cached coinbase count for address.
        
        Args:
            address: Bitcoin address to check
            
        Returns:
            Number of coinbase transactions found for this address
        """
        with self.cache_lock:
            addr_data = self.cache_data["addresses"].get(address, {})
            return addr_data.get("total_coinbase_count", 0)
    
    def add_new_address(self, address: str, scan_from_height: Optional[int] = None) -> bool:
        """
        Add a new address to monitoring and perform initial scan using transaction history.
        
        Args:
            address: Bitcoin address to monitor
            scan_from_height: Minimum height to consider (for filtering, optional)
            
        Returns:
            True if successfully added and scanned
        """
        print(f"👁️ Adding new address to block reward monitoring: {self._crop_address_for_log(address)}")
        
        with self.cache_lock:
            # Check if address already exists
            if address in self.cache_data["addresses"]:
                print(f"📍 Address {self._crop_address_for_log(address)} already in cache")
                return True
            
            # Initialize address entry
            current_height = self.get_current_block_height()
            if current_height is None:
                print(f"❌ Cannot get current block height, cannot add address")
                return False
            
            # Set minimum height for filtering (default to block 1 for complete history)
            min_height = scan_from_height if scan_from_height is not None else 1
            
            print(f"⏳ Performing transaction history scan for {self._crop_address_for_log(address)} (filtering blocks >= {min_height})")
            
            # Perform historical scan using transaction history API
            heights = self._scan_address_history(address, min_height, current_height)
            if heights is None:
                return False
            coinbase_count = len(heights)
            
            # Add to cache
            self.cache_data["addresses"][address] = {
                "total_coinbase_count": coinbase_count,
                "synced_height": current_height,
                "last_updated": time.time(),
                "first_block_found": min(heights, default=None),
                "latest_block_found": max(heights, default=None),
                "scan_method": "transaction_history"  # Track which method was used
            }
            
            # Update global sync height
            self.cache_data["global_sync_height"] = max(
                self.cache_data["global_sync_height"], 
                current_height
            )
            
            self._save_cache()
            
            print(f"✅ Address {self._crop_address_for_log(address)} added with {coinbase_count} coinbase transactions found")
            return True
    
    def _get_json(self, url: str):
        """GET from the configured instance. Raises on an HTTP error."""
        response = http_session().get(url, timeout=self._mempool_timeout(30),
                                      verify=self._get_mempool_verify_ssl(),
                                      proxies=self._get_mempool_proxies())
        response.raise_for_status()
        return response.json()

    def _iter_confirmed_transactions(self, address: str):
        """
        Yield an address's confirmed transactions, newest first.

        Each further page is asked for by the last txid of the one before.
        How that is spelled depends on the backend behind the instance:
        /txs/chain/{txid} with an esplora backend, ?after_txid= with an
        electrum one. A server that understands neither repeats the first page,
        so a page without a new transaction ends the history as well.
        """
        base = f"{self._get_mempool_base_url()}/address/{address}/txs"
        seen = set()
        url = base
        last_txid = None
        for _ in range(self._MAX_HISTORY_PAGES):
            try:
                transactions = self._get_json(url)
            except Exception:
                if last_txid is None:
                    raise
                transactions = self._get_json(f"{base}?after_txid={last_txid}")
            confirmed = [tx for tx in transactions
                         if tx.get('status', {}).get('block_height') and tx['txid'] not in seen]
            yield from confirmed
            if not confirmed or len(transactions) < self._MIN_HISTORY_PAGE:
                return
            seen.update(tx['txid'] for tx in confirmed)
            last_txid = confirmed[-1]['txid']
            url = f"{base}/chain/{last_txid}"
        print(f"⚠️ History of {self._crop_address_for_log(address)} is longer than "
              f"{self._MAX_HISTORY_PAGES} pages - older transactions not checked")

    # The smallest full page any backend returns; anything shorter is the last.
    _MIN_HISTORY_PAGE = 10
    _MAX_HISTORY_PAGES = 400

    @staticmethod
    def _is_coinbase_tx(tx: Dict) -> bool:
        """Whether a transaction is a coinbase, in any of the ways APIs say so."""
        vin = tx.get('vin', [])
        return len(vin) == 1 and bool(vin[0].get('is_coinbase')
                                      or 'coinbase' in vin[0]
                                      or vin[0].get('txid') == '0' * 64)

    def _scan_address_history(self, address: str, start_height: int, end_height: int) -> Optional[List[int]]:
        """
        Find the blocks in a height range whose coinbase paid an address.

        Reads the address's own transaction history, which is far cheaper than
        going through the blocks.

        Returns:
            Heights of the blocks found, newest first, or None when the history
            could not be read, so that a caller does not record the range as done
        """
        name = self._crop_address_for_log(address)
        print(f"👁️ Scanning transaction history for address {name}")
        heights = []
        try:
            for tx in self._iter_confirmed_transactions(address):
                height = tx['status']['block_height']
                if height < start_height:
                    break  # newest first, so everything after this is older
                if height <= end_height and self._is_coinbase_tx(tx):
                    heights.append(height)
                    print(f"🎯 Found coinbase transaction at height {height}: {tx['txid']}")
        except Exception as e:
            print(f"❌ Error scanning address history for {name}: {e}")
            return None
        print(f"✅ Scan complete: {len(heights)} coinbase transactions found for {name}")
        return heights

    def update_for_new_block(self, block_hash: str, block_height: int) -> bool:
        """
        Update cache when a new block is found.
        
        Args:
            block_hash: Hash of the new block
            block_height: Height of the new block
            
        Returns:
            True if cache was updated
        """
        try:
            base_url = self._get_mempool_base_url()
            verify_ssl = self._get_mempool_verify_ssl()
            
            # Get block transactions
            txids_response = http_session().get(f"{base_url}/block/{block_hash}/txids", timeout=self._mempool_timeout(10), verify=verify_ssl,
                                          proxies=self._get_mempool_proxies())
            if not txids_response.ok:
                return False
            
            txids = txids_response.json()
            if not txids:
                return False
            
            # Get coinbase transaction (first in list)
            coinbase_txid = txids[0]
            
            # Get coinbase transaction details
            tx_response = http_session().get(f"{base_url}/tx/{coinbase_txid}", timeout=self._mempool_timeout(10), verify=verify_ssl,
                                       proxies=self._get_mempool_proxies())
            if not tx_response.ok:
                return False
            
            tx_data = tx_response.json()
            
            # Check if coinbase pays to any of our monitored addresses
            updated = False
            
            with self.cache_lock:
                monitored_addresses = set(self.cache_data["addresses"].keys())
                
                for vout in tx_data.get('vout', []):
                    address = vout.get('scriptpubkey_address')
                    if address in monitored_addresses:
                        # Update cache for this address
                        addr_data = self.cache_data["addresses"][address]
                        addr_data["total_coinbase_count"] += 1
                        addr_data["synced_height"] = block_height
                        addr_data["last_updated"] = time.time()
                        addr_data["latest_block_found"] = block_height
                        
                        if addr_data.get("first_block_found") is None:
                            addr_data["first_block_found"] = block_height
                        
                        updated = True
                        
                        value_btc = vout.get('value', 0) / 1e8
                        print(f"🎯 Block reward found! {address}: {value_btc:.8f} BTC at height {block_height}")
                
                # Update synced_height for ALL monitored addresses (even those without rewards in this block)
                # This prevents rescanning blocks that didn't contain rewards on restart
                for address in monitored_addresses:
                    addr_data = self.cache_data["addresses"][address]
                    # Only update if this block is newer than current synced height
                    if block_height > addr_data.get("synced_height", 0):
                        addr_data["synced_height"] = block_height
                        addr_data["last_updated"] = time.time()
                
                # Update global sync height
                self.cache_data["global_sync_height"] = max(
                    self.cache_data["global_sync_height"], 
                    block_height
                )
            
            # Always save cache after updating global sync height
            # This ensures we don't rescan blocks on restart, even if no rewards were found
            self._save_cache()
            
            return updated
            
        except Exception as e:
            print(f"❌ Error updating cache for new block {block_hash}: {e}")
            return False
    
    def sync_address_to_current(self, address: str) -> bool:
        """
        Sync a specific address to current blockchain height.
        Reads the address's history back to the last synced block.
        
        Args:
            address: Address to sync
            
        Returns:
            True if sync completed successfully
        """
        current_height = self.get_current_block_height()
        if current_height is None:
            return False
        
        with self.cache_lock:
            addr_data = self.cache_data["addresses"].get(address)
            if not addr_data:
                print(f"⚠️ Address {self._crop_address_for_log(address)} not in cache, cannot sync")
                return False
            
            synced_height = addr_data.get("synced_height", 0)
            
            if synced_height >= current_height:
                print(f"✅ Address {self._crop_address_for_log(address)} already synced to height {synced_height}")
                return True
            
            blocks_to_sync = current_height - synced_height
            print(f"⚙️ Syncing address {self._crop_address_for_log(address)} from height {synced_height + 1} to {current_height} ({blocks_to_sync} blocks)")
            
            heights = self._scan_address_history(address, synced_height + 1, current_height)
            if heights is None:
                return False

            # Update cache
            new_coinbase_count = len(heights)
            addr_data["total_coinbase_count"] += new_coinbase_count
            if heights:
                known = [h for h in (addr_data.get("first_block_found"),
                                     addr_data.get("latest_block_found")) if h is not None]
                addr_data["first_block_found"] = min(heights + known)
                addr_data["latest_block_found"] = max(heights + known)
            addr_data["synced_height"] = current_height
            addr_data["last_updated"] = time.time()
            
            self._save_cache()
            
            print(f"✅ Address {self._crop_address_for_log(address)} synced: +{new_coinbase_count} new coinbase transactions")
            return True
    
    def sync_all_addresses(self) -> bool:
        """
        Sync all monitored addresses to current blockchain height.
        This is used for recovery when the system was down.
        
        Returns:
            True if all addresses synced successfully
        """
        current_height = self.get_current_block_height()
        if current_height is None:
            return False
        
        with self.cache_lock:
            addresses = list(self.cache_data["addresses"].keys())
        
        success_count = 0
        for address in addresses:
            if self.sync_address_to_current(address):
                success_count += 1
        
        # Update global sync height to current blockchain height after sync
        with self.cache_lock:
            self.cache_data["global_sync_height"] = current_height
            self._save_cache()
        
        if len(addresses) > 0:
            print(f"💾 Sync complete: {success_count}/{len(addresses)} addresses synced successfully")
        return success_count == len(addresses)
    
    def remove_address(self, address: str) -> bool:
        """
        Remove an address from monitoring.
        
        Args:
            address: Address to remove
            
        Returns:
            True if address was removed
        """
        with self.cache_lock:
            if address in self.cache_data["addresses"]:
                del self.cache_data["addresses"][address]
                self._save_cache()
                print(f"🗑️ Removed address {address} from block reward cache")
                return True
            else:
                print(f"⚠️ Address {address} not found in cache")
                return False
    
    def update_monitored_addresses(self, addresses: List[str]) -> bool:
        """
        Update the list of monitored addresses based on configuration.
        Adds new addresses and removes old ones.
        
        Args:
            addresses: List of addresses to monitor
            
        Returns:
            True if update completed successfully
        """
        with self.cache_lock:
            current_addresses = set(self.cache_data["addresses"].keys())
            new_addresses = set(addresses)
            
            # Remove addresses no longer in config
            to_remove = current_addresses - new_addresses
            for address in to_remove:
                self.remove_address(address)
            
            # Add new addresses
            to_add = new_addresses - current_addresses
            for address in to_add:
                self.add_new_address(address)
            
            return True
