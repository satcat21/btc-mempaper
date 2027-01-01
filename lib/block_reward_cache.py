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
import time
import threading
from lib.mempool_api import MempoolAPI
from utils.privacy_utils import BitcoinPrivacyMasker
from typing import Dict, List, Optional

try:
    from managers.unified_secure_cache import get_unified_cache
    UNIFIED_CACHE_AVAILABLE = True
except ImportError:
    UNIFIED_CACHE_AVAILABLE = False
    print("⚠️ Unified secure cache not available, using local cache")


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
        
        self.use_secure_cache = UNIFIED_CACHE_AVAILABLE
        if self.use_secure_cache:
            try:
                self.unified_cache = get_unified_cache()
            except Exception as e:
                print(f"⚠️ Failed to initialize secure cache: {e}")
                self.use_secure_cache = False
        
        self._load_cache()
        
        # Only log initialization if there are addresses to monitor
        if len(self.cache_data['addresses']) > 0:
            print(f"🗄️ Block reward cache initialized with {len(self.cache_data['addresses'])} addresses")
            if self.cache_data['global_sync_height'] > 0:
                print(f"💾 Global sync height: {self.cache_data['global_sync_height']}")
    
    def _mempool(self) -> MempoolAPI:
        """A client for the configured instance, which a save may have changed."""
        config = self.config_manager.get_current_config() if self.config_manager else {}
        return MempoolAPI.from_config(config)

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
            stored = self._read_stored()
        except Exception as e:
            print(f"❌ Error loading cache: {e}")
            stored = None
        if stored and self._validate_cache_structure(stored):
            self.cache_data = stored
        else:
            print("📁 No usable block reward cache, starting a new one")
            self._save_cache()

    def _read_stored(self) -> Optional[Dict]:
        if self.use_secure_cache:
            return self.unified_cache.get_cache("block_reward_cache")
        os.makedirs(os.path.dirname(self.cache_file) or '.', exist_ok=True)
        if not os.path.exists(self.cache_file):
            return None
        with open(self.cache_file, 'r') as f:
            return json.load(f)
    
    def _validate_cache_structure(self, data: Dict) -> bool:
        """Validate cache data structure."""
        required_keys = ["addresses", "global_sync_height", "cache_version"]
        return all(key in data for key in required_keys)
    
    def _save_cache(self):
        """Save cache to secure storage or file."""
        try:
            with self.cache_lock:
                self.cache_data["last_updated"] = time.time()
                
                if self.use_secure_cache:
                    self.unified_cache.set_cache("block_reward_cache", self.cache_data)
                else:
                    # Fallback to individual file
                    # Create backup before saving
                    if os.path.exists(self.cache_file):
                        backup_file = f"{self.cache_file}.backup"
                        import shutil
                        shutil.copy2(self.cache_file, backup_file)
                    
                    with open(self.cache_file, 'w') as f:
                        json.dump(self.cache_data, f, indent=2)
                    
        except Exception as e:
            print(f"❌ Error saving cache: {e}")
            if self.use_secure_cache:
                print("⚙️ Falling back to individual cache file")
                self.use_secure_cache = False
                self._save_cache()
    
    def get_current_block_height(self) -> Optional[int]:
        """Get current blockchain height from mempool API."""
        return self._mempool().get_tip_height() or None
    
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
            
            current_height = self.get_current_block_height()
            if current_height is None:
                print("❌ Cannot get current block height, cannot add address")
                return False
            
            # Set minimum height for filtering (default to block 1 for complete history)
            min_height = scan_from_height if scan_from_height is not None else 1
            
            print(f"⏳ Performing transaction history scan for {self._crop_address_for_log(address)} (filtering blocks >= {min_height})")
            
            heights = self._scan_address_history(address, min_height, current_height)
            if heights is None:
                return False
            coinbase_count = len(heights)
            
            self.cache_data["addresses"][address] = {
                "total_coinbase_count": coinbase_count,
                "synced_height": current_height,
                "last_updated": time.time(),
                "first_block_found": min(heights, default=None),
                "latest_block_found": max(heights, default=None),
                "scan_method": "transaction_history"  # Track which method was used
            }
            
            self.cache_data["global_sync_height"] = max(
                self.cache_data["global_sync_height"], 
                current_height
            )
            
            self._save_cache()
            
            print(f"✅ Address {self._crop_address_for_log(address)} added with {coinbase_count} coinbase transactions found")
            return True
    
    def _iter_confirmed_transactions(self, address: str):
        """
        Yield an address's confirmed transactions, newest first.

        Each further page is asked for by the last txid of the one before.
        How that is spelled depends on the backend behind the instance:
        /txs/chain/{txid} with an esplora backend, ?after_txid= with an
        electrum one. A server that understands neither repeats the first page,
        so a page without a new transaction ends the history as well.
        """
        mempool = self._mempool()
        base = f"/address/{address}/txs"
        seen = set()
        url = base
        last_txid = None
        for _ in range(self._MAX_HISTORY_PAGES):
            try:
                transactions = mempool.get_json(url, 30)
            except Exception:
                if last_txid is None:
                    raise
                transactions = mempool.get_json(f"{base}?after_txid={last_txid}", 30)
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
            print(f"❌ Error scanning address history for {name}: {BitcoinPrivacyMasker.mask_text(str(e))}")
            return None
        print(f"✅ Scan complete: {len(heights)} coinbase transactions found for {name}")
        return heights

    def record_block(self, block_height: int, rewards: Dict[str, int]):
        """
        Count the rewards of a new block.

        An address whose last checked block is not the one before this was not
        watched in between, so its history is read instead.

        Args:
            block_height: Height of the new block
            rewards: How many coinbase outputs of the block paid each address
        """
        with self.cache_lock:
            behind = []
            for address, entry in self.cache_data["addresses"].items():
                synced_height = entry.get("synced_height", 0)
                if synced_height < block_height - 1:
                    behind.append(address)
                elif synced_height < block_height:
                    self._count_block(entry, block_height, rewards.get(address, 0))
            self.cache_data["global_sync_height"] = max(
                self.cache_data["global_sync_height"], block_height)
            self._save_cache()
        for address in behind:
            self.sync_address_to_current(address)

    @staticmethod
    def _count_block(entry: Dict, block_height: int, rewards: int):
        entry["synced_height"] = block_height
        entry["last_updated"] = time.time()
        if rewards:
            entry["total_coinbase_count"] += rewards
            entry["latest_block_found"] = block_height
            if entry.get("first_block_found") is None:
                entry["first_block_found"] = block_height
    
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
                print(f"🗑️ Removed address {self._crop_address_for_log(address)} from block reward cache")
                return True
            else:
                print(f"⚠️ Address {self._crop_address_for_log(address)} not found in cache")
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
            
            to_remove = current_addresses - new_addresses
            for address in to_remove:
                self.remove_address(address)
            
            to_add = new_addresses - current_addresses
            for address in to_add:
                self.add_new_address(address)
            
            return True
