"""The cache of derived addresses on disk, sealed when Tang is switched on."""

import os
import threading
from typing import Any
from managers.secure_config_manager import SecureConfigManager


class SecureCacheManager:
    """Reads and writes one cache file that holds sensitive address data."""

    def __init__(self, cache_file: str):
        """
        Args:
            cache_file: Path of the cache; stored as <name>.sensitive.json
        """
        self.cache_file = cache_file
        self.encrypted_cache_file = cache_file.replace('.json', '.sensitive.json')
        self.cache_lock = threading.RLock()

        cache_dir = os.path.dirname(cache_file)
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

        # The cache directory has no configuration of its own.
        config_path = ('config/config.json' if cache_dir.startswith('cache')
                       else os.path.join(cache_dir or '.', 'config.json'))
        self.secure_manager = SecureConfigManager(config_path)

    def load_cache(self) -> dict[str, Any]:
        """The cached data, or an empty dictionary if there is none to read."""
        with self.cache_lock:
            if os.path.exists(self.encrypted_cache_file):
                try:
                    stored = self.secure_manager._read_possibly_sealed(self.encrypted_cache_file) or {}
                    if isinstance(stored.get('data'), dict):
                        return stored['data']
                except Exception as e:
                    print(f"⚠️ Error loading address cache: {e}")
            return {}

    def save_cache(self, cache_data: dict[str, Any]) -> bool:
        """Write the cache; True if it was saved."""
        with self.cache_lock:
            try:
                self.secure_manager._write_possibly_sealed(self.encrypted_cache_file, {
                    '_version': '2.0',
                    '_cache_type': 'address_derivation',
                    'data': cache_data,
                })
                return True
            except Exception as e:
                print(f"❌ Error saving cache: {e}")
                return False

    def clear_cache(self) -> bool:
        """Delete the cache file."""
        if os.path.exists(self.encrypted_cache_file):
            try:
                os.remove(self.encrypted_cache_file)
                print(f"🗑️ Cleared cache: {self.encrypted_cache_file}")
                return True
            except Exception as e:
                print(f"⚠️ Failed to clear {self.encrypted_cache_file}: {e}")
                return False
        else:
            print(f"ℹ️ No cache file to clear: {self.encrypted_cache_file}")
            return True
