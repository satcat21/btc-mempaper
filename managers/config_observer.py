"""
Cache of the addresses derived from extended keys.

Deriving them takes seconds on a Pi Zero, so the result is kept on disk.
"""

import threading
import time
from typing import List, Optional

from managers.secure_cache_manager import SecureCacheManager
from utils.privacy_utils import BitcoinPrivacyMasker

_shared_cache_manager = None
_shared_cache_manager_lock = threading.Lock()


def get_async_cache_manager() -> 'AsyncAddressCacheManager':
    """The one AsyncAddressCacheManager of this process.

    The callers - each WalletBalanceAPI, and through it each ImageRenderer - are
    rebuilt on every config change and every wallet scan. With a manager each,
    what one of them caches would stay unknown to the others.
    """
    global _shared_cache_manager
    with _shared_cache_manager_lock:
        if _shared_cache_manager is None:
            _shared_cache_manager = AsyncAddressCacheManager()
        return _shared_cache_manager


class AsyncAddressCacheManager:
    """Remembers derived addresses. Use get_async_cache_manager() to get it."""

    def __init__(self, cache_file: str = "cache/async_wallet_address_cache.json"):
        # Stored as <name>.sensitive.json.
        self.secure_cache_manager = SecureCacheManager(cache_file)
        self.cache = self.secure_cache_manager.load_cache()

    def _save_cache(self) -> bool:
        return self.secure_cache_manager.save_cache(self.cache)

    def get_addresses(self, cache_key: str) -> Optional[List[str]]:
        """
        Get cached addresses for a simple cache key (used by wallet_balance_api).
        
        Args:
            cache_key: Cache key in format "xpub...:count"
            
        Returns:
            List of addresses if cached, None if not found
        """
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
        
        self._save_cache()
        print(f"💾 Cached {len(addresses)} addresses for {BitcoinPrivacyMasker.mask_text(cache_key)}")
    
    def invalidate_cache(self, pattern: str = None):
        """
        Invalidate cache entries matching a pattern.
        
        Args:
            pattern: Pattern to match cache keys (if None, clears all)
        """
        if pattern is None:
            self.cache.clear()
            print("🗑️ Cleared all async cache entries")
        else:
            keys_to_remove = [k for k in self.cache.keys() if pattern in k]
            for key in keys_to_remove:
                del self.cache[key]
            print(f"🗑️ Cleared {len(keys_to_remove)} async cache entries matching '{pattern}'")
        
        self._save_cache()
