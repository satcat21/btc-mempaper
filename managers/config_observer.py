"""
Cache of the addresses derived from extended keys.

Deriving them takes seconds on a Pi Zero, so the result is kept on disk.
"""

import threading
import time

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

    def reload(self):
        """Read the cache again, as another process may have written it."""
        self.cache = self.secure_cache_manager.load_cache()

    def _save_cache(self) -> bool:
        return self.secure_cache_manager.save_cache(self.cache)

    def get_addresses(self, cache_key: str) -> list[str] | None:
        """The addresses stored under a key such as "xpub...:20", or None."""
        entry = self.cache.get(cache_key)
        # Files of old versions hold the bare list.
        return entry.get('addresses') if isinstance(entry, dict) else entry

    def cache_addresses(self, cache_key: str, addresses: list[str]):
        """Store the addresses of a key."""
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

    def drop_superseded(self, prefix: str, keep_key: str) -> int:
        """Delete the entries whose key starts with prefix, apart from keep_key.
        Returns how many there were."""
        stale = [key for key in self.cache if key.startswith(prefix) and key != keep_key]
        for key in stale:
            del self.cache[key]
        if stale:
            self._save_cache()
        return len(stale)

    def invalidate_cache(self, pattern: str = ''):
        """Delete the entries whose key contains pattern, by default all."""
        keys = [key for key in self.cache if pattern in key]
        for key in keys:
            del self.cache[key]
        print(f"🗑️ Cleared {len(keys)} cached address lists")
        self._save_cache()
