"""
Configuration Observer and Asynchronous Address Cache Manager

Monitors wallet configuration changes and proactively rebuilds address cache
to ensure instant access during balance fetching operations.

"""

import json
import hashlib
import time
import threading
import os
from typing import Dict, List, Optional, Tuple
import queue

from lib.address_derivation import AddressDerivation
from lib.wallet_balance_api import EXTENDED_KEY_PREFIXES

# Optional import for secure cache - graceful fallback if not available
try:
    from managers.secure_cache_manager import SecureCacheManager
    SECURE_CACHE_AVAILABLE = True
except ImportError:
    SECURE_CACHE_AVAILABLE = False


class ConfigurationObserver:
    """Monitors configuration changes and triggers cache updates."""
    
    def __init__(self, config_file: str = "config.json", cache_manager: 'AsyncAddressCacheManager' = None):
        """
        Initialize configuration observer.
        
        Args:
            config_file: Path to configuration file to monitor
            cache_manager: Cache manager to notify of changes
        """
        self.config_file = config_file
        self.cache_manager = cache_manager
        self.last_config_hash = None
        self.last_wallet_config_hash = None
        self.is_monitoring = False
        self.monitor_thread = None
        self.stop_event = threading.Event()
        
        # Initialize with current config
        self._update_config_hashes()
    
    def _calculate_config_hash(self, config: Dict) -> str:
        """Calculate hash of entire configuration."""
        config_str = json.dumps(config, sort_keys=True)
        return hashlib.sha256(config_str.encode()).hexdigest()
    
    def _calculate_wallet_config_hash(self, config: Dict) -> str:
        """Calculate hash of wallet-specific configuration."""
        wallet_config = {
            "xpub_derivation_count": config.get("xpub_derivation_count", 20)
        }
        config_str = json.dumps(wallet_config, sort_keys=True)
        return hashlib.sha256(config_str.encode()).hexdigest()
    
    def _load_config(self) -> Optional[Dict]:
        """Load configuration from file."""
        try:
            if os.path.exists(self.config_file):
                with open(self.config_file, 'r') as f:
                    return json.load(f)
        except Exception as e:
            print(f"⚠️ Error loading config: {e}")
        return None
    
    def _update_config_hashes(self):
        """Update stored configuration hashes."""
        config = self._load_config()
        if config:
            self.last_config_hash = self._calculate_config_hash(config)
            self.last_wallet_config_hash = self._calculate_wallet_config_hash(config)
    
    def check_for_changes(self) -> Dict[str, bool]:
        """
        Check for configuration changes.
        
        Returns:
            Dict indicating which types of changes were detected
        """
        config = self._load_config()
        if not config:
            return {"config_changed": False, "wallet_config_changed": False}
        
        current_config_hash = self._calculate_config_hash(config)
        current_wallet_config_hash = self._calculate_wallet_config_hash(config)
        
        config_changed = current_config_hash != self.last_config_hash
        wallet_config_changed = current_wallet_config_hash != self.last_wallet_config_hash
        
        if config_changed:
            print(f"📋 Configuration change detected")
            self.last_config_hash = current_config_hash
        
        if wallet_config_changed:
            print(f"💳 Wallet configuration change detected")
            self.last_wallet_config_hash = current_wallet_config_hash
            
            # Notify cache manager
            if self.cache_manager:
                self.cache_manager.queue_cache_rebuild(config)
        
        return {
            "config_changed": config_changed,
            "wallet_config_changed": wallet_config_changed
        }
    
    def start_monitoring(self, check_interval: float = 2.0):
        """
        Start monitoring configuration file for changes.
        
        Args:
            check_interval: Seconds between configuration checks
        """
        if self.is_monitoring:
            return
        
        self.is_monitoring = True
        self.stop_event.clear()
        
        def monitor_loop():
            print(f"👁️ Started monitoring {self.config_file} (every {check_interval}s)")
            
            while not self.stop_event.wait(check_interval):
                try:
                    self.check_for_changes()
                except Exception as e:
                    print(f"⚠️ Error during config monitoring: {e}")
        
        self.monitor_thread = threading.Thread(target=monitor_loop, daemon=True)
        self.monitor_thread.start()
    
    def stop_monitoring(self):
        """Stop monitoring configuration file."""
        if self.is_monitoring:
            self.stop_event.set()
            if self.monitor_thread:
                self.monitor_thread.join(timeout=5.0)
            self.is_monitoring = False
            print(f"🛑 Stopped monitoring {self.config_file}")


_shared_cache_manager = None
_shared_cache_manager_lock = threading.Lock()


def get_async_cache_manager() -> 'AsyncAddressCacheManager':
    """The one AsyncAddressCacheManager of this process.

    Every manager starts a worker thread that lives as long as the process,
    and the callers that need one - each WalletBalanceAPI, and through it each
    ImageRenderer - are rebuilt on every config change and every wallet scan.
    Constructing a manager each time leaked a worker per block: after a week,
    hundreds of them on a Pi Zero, enough to hold the CPU near 100%. They also
    each held their own copy of the cache, so a rebuild in one was invisible
    to the others. Sharing one fixes both.
    """
    global _shared_cache_manager
    with _shared_cache_manager_lock:
        if _shared_cache_manager is None:
            _shared_cache_manager = AsyncAddressCacheManager()
        return _shared_cache_manager


class AsyncAddressCacheManager:
    """Manages asynchronous address derivation and caching.

    Use get_async_cache_manager() rather than constructing one: each instance
    owns a worker thread.
    """

    # Put on the queue by stop_worker(); the worker exits when it takes it.
    _STOP = {"type": "stop"}

    def __init__(self, cache_file: str = "cache/async_wallet_address_cache.sensitive.json"):
        """
        Initialize async cache manager.
        
        Args:
            cache_file: Path to cache file (uses secure encrypted cache)
        """
        # Always use the base name without .secure for the SecureCacheManager
        # The SecureCacheManager will automatically handle the .sensitive.json file
        if cache_file.endswith('.sensitive.json'):
            cache_file = cache_file.replace('.sensitive.json', '.json')
        self.cache_file = cache_file
        self.address_derivation = AddressDerivation()
        
        # Initialize cache with security if available
        if SECURE_CACHE_AVAILABLE:
            self.secure_cache_manager = SecureCacheManager(self.cache_file)
            self.cache = self.secure_cache_manager.load_cache()
            # print(f"🔐 Using secure encrypted async cache")
        else:
            print(f"❌ Secure cache unavailable - cannot initialize cache manager")
            self.cache = {}
        
        self.work_queue = queue.Queue()
        self.worker_thread = None
        self.is_running = False
        self.stop_event = threading.Event()
        self.callbacks = []  # Callbacks to notify when cache updates complete
        
        # Start worker thread
        self.start_worker()
    
    def _load_cache(self) -> Dict:
        """Load cache from file."""
        try:
            if os.path.exists(self.cache_file):
                with open(self.cache_file, 'r') as f:
                    cache = json.load(f)
                    print(f"📂 Loaded async address cache with {len(cache)} entries")
                    return cache
        except Exception as e:
            print(f"⚠️ Failed to load async cache: {e}")
        
        return {}
    
    def _save_cache(self) -> bool:
        """Save cache to file."""
        if hasattr(self, 'secure_cache_manager') and SECURE_CACHE_AVAILABLE:
            # Use secure cache manager
            return self.secure_cache_manager.save_cache(self.cache)
        else:
            print(f"❌ Secure cache manager not available - cannot save cache")
            return False
    
    def _calculate_cache_key(self, config: Dict) -> str:
        """Calculate cache key for configuration."""
        wallet_config = {
            "xpub_derivation_count": config.get("xpub_derivation_count", 20)
        }
        config_str = json.dumps(wallet_config, sort_keys=True)
        return hashlib.sha256(config_str.encode()).hexdigest()[:16]
    
    def get_cached_addresses(self, config: Dict) -> Optional[Dict[str, List[str]]]:
        """
        Get cached addresses for configuration.
        
        Args:
            config: Wallet configuration
            
        Returns:
            Dict mapping XPUBs to their derived addresses, or None if not cached
        """
        cache_key = self._calculate_cache_key(config)
        
        if cache_key in self.cache:
            cached_entry = self.cache[cache_key]
            print(f"🚀 Async cache HIT for wallet config")
            return cached_entry.get("address_mapping", {})
        
        return None
    
    def get_addresses(self, cache_key: str) -> Optional[List[str]]:
        """
        Get cached addresses for a simple cache key (used by wallet_balance_api).
        
        Args:
            cache_key: Cache key in format "xpub...:count"
            
        Returns:
            List of addresses if cached, None if not found
        """
        # Check if this key exists in our cache as a simple entry
        if cache_key in self.cache:
            entry = self.cache[cache_key]
            if isinstance(entry, dict) and 'addresses' in entry:
                return entry['addresses']
            elif isinstance(entry, list):
                # Legacy format - just a list of addresses
                return entry
        
        return None
    
    def cache_addresses(self, cache_key: str, addresses: List[str]):
        """
        Cache addresses for a simple cache key (used by wallet_balance_api).
        
        Args:
            cache_key: Cache key in format "xpub...:count"
            addresses: List of addresses to cache
        """
        existing = self.cache.get(cache_key)
        if isinstance(existing, dict) and existing.get('addresses') == addresses:
            # A caller that waited on another scan's result hands the same list
            # back: rewriting it only costs a disk write and a log line.
            return
        self.cache[cache_key] = {
            'addresses': addresses,
            'timestamp': time.time(),
            'count': len(addresses)
        }
        
        # Save cache immediately for simple caching
        self._save_cache()
        print(f"💾 Cached {len(addresses)} addresses for {cache_key[:20]}...")
    
    def get_addresses_with_indices(self, cache_key: str) -> Optional[List[Tuple[str, int]]]:
        """
        Get cached addresses with their derivation indices.
        
        Args:
            cache_key: Cache key in format "xpub...:count"
            
        Returns:
            List of (address, index) tuples if cached, None if not found
        """
        # Check if this key exists in our cache as a simple entry
        if cache_key in self.cache:
            entry = self.cache[cache_key]
            if isinstance(entry, dict) and 'addresses' in entry:
                # Return addresses with sequential indices
                addresses = entry['addresses']
                return [(addr, idx) for idx, addr in enumerate(addresses)]
            elif isinstance(entry, list):
                # Legacy format - just a list of addresses
                return [(addr, idx) for idx, addr in enumerate(entry)]
        
        return None
    
    def invalidate_cache(self, pattern: str = None):
        """
        Invalidate cache entries matching a pattern.
        
        Args:
            pattern: Pattern to match cache keys (if None, clears all)
        """
        if pattern is None:
            # Clear all cache
            self.cache.clear()
            print(f"🗑️ Cleared all async cache entries")
        else:
            # Clear entries matching pattern
            keys_to_remove = [k for k in self.cache.keys() if pattern in k]
            for key in keys_to_remove:
                del self.cache[key]
            print(f"🗑️ Cleared {len(keys_to_remove)} async cache entries matching '{pattern}'")
        
        self._save_cache()
    
    def queue_cache_rebuild(self, config: Dict):
        """
        Queue a cache rebuild for the given configuration.
        
        Args:
            config: Wallet configuration that changed
        """
        work_item = {
            "type": "rebuild_cache",
            "config": config,
            "timestamp": time.time()
        }
        
        try:
            # Clear any existing rebuild tasks for efficiency
            temp_queue = queue.Queue()
            rebuild_queued = False
            
            while not self.work_queue.empty():
                try:
                    item = self.work_queue.get_nowait()
                    if item["type"] != "rebuild_cache":
                        temp_queue.put(item)
                    else:
                        rebuild_queued = True
                except queue.Empty:
                    break
            
            # Put back non-rebuild items
            while not temp_queue.empty():
                self.work_queue.put(temp_queue.get())
            
            # Add the new rebuild task
            self.work_queue.put(work_item)
            
            if not rebuild_queued:
                print(f"📋 Queued address cache rebuild")
            else:
                print(f"📋 Replaced existing cache rebuild task")
                
        except Exception as e:
            print(f"⚠️ Failed to queue cache rebuild: {e}")
    
    def _derive_both_chains(self, xpub: str, count: int) -> List[str]:
        """
        Derive count addresses from each of an xpub's two chains.

        Chain 0 holds the receive addresses, chain 1 the change a wallet pays
        itself when it spends. A cache built from the receive chain alone
        reports a balance short by everything sitting in change.
        """
        addresses = []
        for chain in (AddressDerivation.CHAIN_RECEIVE, AddressDerivation.CHAIN_CHANGE):
            addresses += [addr for addr, _ in
                          self.address_derivation.derive_addresses(xpub, count, chain=chain)]
        return addresses

    def _rebuild_cache(self, config: Dict):
        """
        Rebuild address cache for configuration.
        
        Args:
            config: Wallet configuration
        """
        try:
            start_time = time.time()
            
            # Get wallet entries from modern table format
            wallet_entries = config.get("wallet_balance_addresses_with_comments", [])
            derivation_count = config.get("xpub_derivation_count", 20)
            
            if not wallet_entries:
                print(f"📋 No wallet entries to cache")
                return
            
            print(f"⚙️ Rebuilding address cache for {len(wallet_entries)} entries...")
            
            # Separate XPUBs/ZPUBs and regular addresses
            xpubs = [entry for entry in wallet_entries if entry.lower().startswith(EXTENDED_KEY_PREFIXES)]
            addresses = [entry for entry in wallet_entries if not entry.lower().startswith(EXTENDED_KEY_PREFIXES)]
            
            address_mapping = {}
            total_derived = 0
            
            # Derive addresses for each XPUB/ZPUB
            for xpub in xpubs:
                try:
                    # Check if gap limit detection is enabled
                    enable_gap_limit = config.get("xpub_enable_gap_limit", False)
                    
                    if enable_gap_limit:
                        print(f"⚙️ Running gap limit detection for new ZPUB {xpub[:20]}...")
                        # Import gap limit detection from wallet balance API
                        try:
                            from lib.wallet_balance_api import WalletBalanceAPI
                            temp_api = WalletBalanceAPI(config)
                            derived_addresses, final_count = temp_api.derive_addresses_with_gap_limit(xpub)
                            address_list = [addr for addr, idx in derived_addresses]
                            print(f"✅ Gap limit detection: 20 → {final_count} addresses for {xpub[:20]}...")
                        except Exception as gap_error:
                            print(f"⚠️ Gap limit detection failed for {xpub[:20]}...: {gap_error}")
                            print(f"⚙️ Falling back to basic derivation ({derivation_count} addresses)")
                            address_list = self._derive_both_chains(xpub, derivation_count)
                    else:
                        print(f"🔑 Deriving {derivation_count} addresses per chain from {xpub[:20]}... (gap limit disabled)")
                        address_list = self._derive_both_chains(xpub, derivation_count)
                    
                    address_mapping[xpub] = address_list
                    total_derived += len(address_list)
                    
                    print(f"✅ Cached {len(address_list)} addresses for {xpub[:20]}...")
                    
                except Exception as e:
                    print(f"⚠️ Failed to derive addresses for {xpub[:20]}...: {e}")
                    address_mapping[xpub] = []
            
            # Include regular addresses in mapping
            if addresses:
                address_mapping["_direct_addresses"] = addresses
            
            # Calculate cache key and store
            cache_key = self._calculate_cache_key(config)
            
            self.cache[cache_key] = {
                "address_mapping": address_mapping,
                "derivation_count": derivation_count,
                "total_xpubs": len(xpubs),
                "total_addresses": len(addresses),
                "total_derived": total_derived,
                "cached_at": time.time(),
                "build_duration": time.time() - start_time
            }
            
            # Save to disk
            if self._save_cache():
                duration = time.time() - start_time
                print(f"💾 Cache rebuild complete: {total_derived} addresses derived in {duration:.2f}s")
                
                # Notify callbacks
                self._notify_callbacks("cache_rebuilt", {
                    "total_derived": total_derived,
                    "duration": duration,
                    "config": config
                })
            else:
                print(f"❌ Failed to save rebuilt cache")
                
        except Exception as e:
            print(f"⚠️ Error rebuilding cache: {e}")
    
    def _worker_loop(self):
        """Main worker loop for processing async tasks."""
        # Blocks until there is work, with no timeout: an idle worker costs
        # nothing. Polling once a second instead woke every worker for no
        # reason, and under gevent on a Pi Zero each wake-up is not free.
        # stop_worker() ends the wait by queueing _STOP.
        while True:
            work_item = self.work_queue.get()
            try:
                if work_item is self._STOP:
                    return
                if work_item["type"] == "rebuild_cache":
                    self._rebuild_cache(work_item["config"])
            except Exception as e:
                print(f"⚠️ Error in cache worker: {e}")
            finally:
                self.work_queue.task_done()
    
    def start_worker(self):
        """Start the async worker thread."""
        if self.is_running:
            return
        
        self.is_running = True
        self.stop_event.clear()
        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker_thread.start()
    
    def stop_worker(self):
        """Stop the async worker thread."""
        if self.is_running:
            self.stop_event.set()
            self.work_queue.put(self._STOP)
            if self.worker_thread:
                self.worker_thread.join(timeout=5.0)
            self.is_running = False
            print(f"🛑 Stopped async address cache worker")
    
    def _notify_callbacks(self, event_type: str, data: Dict):
        """Notify all callbacks of an event."""
        for callback in self.callbacks:
            try:
                callback(event_type, data)
            except Exception as e:
                print(f"⚠️ Error in cache callback: {e}")
    
    def get_cache_stats(self) -> Dict:
        """Get cache statistics."""
        total_entries = len(self.cache)
        total_addresses = 0
        total_derived = 0
        
        for entry in self.cache.values():
            mapping = entry.get("address_mapping", {})
            for key, addresses in mapping.items():
                if key == "_direct_addresses":
                    total_addresses += len(addresses)
                else:
                    total_derived += len(addresses)
        
        cache_size = 0
        if os.path.exists(self.cache_file):
            cache_size = os.path.getsize(self.cache_file)
        
        return {
            "total_entries": total_entries,
            "total_direct_addresses": total_addresses,
            "total_derived_addresses": total_derived,
            "cache_file_size": cache_size,
            "cache_file": self.cache_file,
            "worker_running": self.is_running,
            "queue_size": self.work_queue.qsize()
        }


class WalletConfigurationManager:
    """Unified manager for wallet configuration monitoring and caching."""
    
    def __init__(self, config_file: str = "config.json"):
        """
        Initialize wallet configuration manager.
        
        Args:
            config_file: Path to configuration file
        """
        self.config_file = config_file
        self.cache_manager = get_async_cache_manager()
        self.observer = ConfigurationObserver(config_file, self.cache_manager)
        
        # Set up initial cache
        self._initialize_cache()
    
    def _initialize_cache(self):
        """Initialize cache with current configuration."""
        try:
            if os.path.exists(self.config_file):
                with open(self.config_file, 'r') as f:
                    config = json.load(f)
                    print(f"⚙️ Initializing address cache...")
                    self.cache_manager.queue_cache_rebuild(config)
        except Exception as e:
            print(f"⚠️ Failed to initialize cache: {e}")
    
    def start_monitoring(self, check_interval: float = 2.0):
        """Start monitoring for configuration changes."""
        self.observer.start_monitoring(check_interval)
    
    def stop_monitoring(self):
        """Stop monitoring and clean up resources."""
        self.observer.stop_monitoring()
        self.cache_manager.stop_worker()
