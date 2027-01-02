"""Storage of the sensitive settings, in a file of their own.

Wallet addresses, admin users and the mempool login live in
config.sensitive.json, which is readable by the service user only and is sealed
against the Tang server when that is switched on.
"""

import os
import json
from typing import Any

from utils.atomic_io import atomic_write_json
from utils.mounts import writable_root


# File names of earlier versions, and what they are renamed to. The content is
# sensitive but not encrypted, so a name with "secure" would mislead.
LEGACY_FILE_RENAMES = [
    ('config/config.secure.json', 'config/config.sensitive.json'),
    ('cache/cache.secure.json', 'cache/cache.sensitive.json'),
    ('cache/async_wallet_address_cache.secure.json',
     'cache/async_wallet_address_cache.sensitive.json'),
]


def migrate_legacy_filenames(root=None):
    """Rename the old .secure.json files, once, keeping their contents.

    Runs before anything opens them. Skips a rename when the new name already
    exists, so an interrupted upgrade cannot clobber converted data with a
    stale copy left behind.
    """
    base = root or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    renamed = []
    for old_rel, new_rel in LEGACY_FILE_RENAMES:
        old_path = os.path.join(base, old_rel)
        new_path = os.path.join(base, new_rel)
        if not os.path.exists(old_path) or os.path.exists(new_path):
            continue
        try:
            os.replace(old_path, new_path)
            renamed.append((old_rel, new_rel))
        except OSError as e:
            print(f"⚠️ Could not rename {old_rel}: {e}")
    for old_rel, new_rel in renamed:
        print(f"🔄 Renamed {old_rel} -> {new_rel}")
    return renamed


# The newest release that reads and converts device-encrypted files.
LAST_DEVICE_KEY_VERSION = '2.23.0'


class SecureConfigManager:
    """Reads and writes the public and the sensitive half of the configuration."""

    def __init__(self, config_file: str = "config/config.json"):
        """
        Initialize secure config manager.

        Args:
            config_file: Path to configuration file
        """
        self.config_file = config_file
        self.encrypted_config_file = "config/config.sensitive.json"

        self.sensitive_fields = {
            'wallet_balance_addresses_with_comments',
            'block_reward_addresses_table',
            'admin_password_hash',
            'admin_users',
            'secret_key',
            # Both halves of the mempool login. Basic auth is a pair, so a
            # username kept in the clear beside a sealed password protects
            # half a credential and names the account the other half opens.
            'mempool_username',
            'mempool_password'
        }

        # The sensitive fields, cached as JSON text against the on-disk stamp of
        # both config files. See get_sensitive_fields_cached.
        self._secure_cache_json = None
        self._secure_cache_stamp = None

    def _config_files_stamp(self):
        """Identity of both config files, for cache invalidation.

        Size is carried alongside mtime because coarse filesystem timestamps
        can put two quick writes in the same tick.
        """
        stamp = []
        for path in (self.config_file, self.encrypted_config_file):
            try:
                st = os.stat(path)
                stamp.append((st.st_mtime_ns, st.st_size))
            except OSError:
                stamp.append(None)
        return tuple(stamp)

    def get_sensitive_fields_cached(self) -> dict[str, Any] | None:
        """The sensitive fields only, without re-reading unchanged files.

        load_secure_config costs two file reads, plus unsealing with Tang, and the
        per-request mempool helpers reach it through
        ConfigManager.get_current_config several times per outgoing HTTP
        request. Keyed on the stamp of both files, so an outside writer is
        still picked up; save_secure_config drops the cache outright.

        Only the sensitive keys are kept, since that is all the caller merges,
        which keeps the cached payload at a handful of keys rather than the
        whole config. The plaintext is held as JSON text and parsed per call,
        so callers get their own objects and cannot mutate what the next
        caller sees.
        """
        stamp = self._config_files_stamp()
        if stamp == self._secure_cache_stamp and self._secure_cache_json is not None:
            return json.loads(self._secure_cache_json)

        if (config := self.load_secure_config()) is None:
            # A failed read is not cached, so the next call retries.
            self._secure_cache_json = None
            self._secure_cache_stamp = None
            return None

        sensitive = {k: v for k, v in config.items() if k in self.sensitive_fields}
        self._secure_cache_json = json.dumps(sensitive)
        self._secure_cache_stamp = stamp
        return sensitive

    def _invalidate_secure_cache(self):
        """Drop the cached plaintext after a write."""
        self._secure_cache_json = None
        self._secure_cache_stamp = None

    def _tang_store(self):
        """The shared Tang store, or None when sealing is genuinely off.

        Imported lazily: tang_store imports this module, so a module-level
        import would be circular.

        Only a disabled configuration returns None. An error propagates: the
        writer would take None for "Tang is off" and write clear text, and
        refusing to write is recoverable while quietly unsealing is not.
        """
        from managers.tang_store import get_shared_store
        store = get_shared_store()
        return store if store.is_enabled() else None

    def _tang_enabled_on_disk(self):
        """Whether sealing is switched on, straight from config.json.

        Used as an independent check so a broken store cannot be mistaken for
        a disabled one.
        """
        try:
            with open(self.config_file, encoding='utf-8') as f:
                return bool(json.load(f).get('tang_enabled'))
        except Exception:
            return False

    def _write_possibly_sealed(self, path, obj):
        """Write JSON, sealed against Tang when that is switched on.

        The plain-config check is a second opinion, not belt-and-braces: if
        sealing is configured, this must not fall back to clear text for any
        reason. Writing plaintext over a sealed file is silent and permanent -
        the protection is gone and nothing says so.
        """
        if (store := self._tang_store()) is None:
            if self._tang_enabled_on_disk():
                raise RuntimeError(
                    'Tang is enabled but the sealed store is unavailable; '
                    'refusing to write this file in clear text')
            atomic_write_json(path, obj, mode=0o600, indent=2)
            return
        payload = json.dumps(obj, indent=2).encode('utf-8')
        store.write_file(path, payload, mode=0o600)

    def _read_possibly_sealed(self, path):
        """Read JSON written by _write_possibly_sealed, or None if absent.

        Handles a file written before Tang was enabled: read_file passes
        unsealed content straight through.
        """
        if (store := self._tang_store()) is None:
            try:
                with open(path, encoding='utf-8') as f:
                    return json.load(f)
            except FileNotFoundError:
                return None
        raw = store.read_file(path)
        return json.loads(raw.decode('utf-8')) if raw else None

    def save_secure_config(self, config: dict[str, Any]) -> bool:
        """
        Save the configuration, with the sensitive fields in their own file.

        Args:
            config: Configuration dictionary

        Returns:
            True if saved successfully
        """
        secure_config = {key: value for key, value in config.items() if key in self.sensitive_fields}
        public_config = {key: value for key, value in config.items() if key not in self.sensitive_fields}
        try:
            # A file of its own as the unit Tang seals, and as it stays 0600
            # while config.json is group-readable.
            #
            # Also written when there is nothing sensitive left, such as after a
            # factory reset, which would leave the old credentials on disk.
            with writable_root():
                atomic_write_json(self.config_file, public_config, indent=2)
                self._write_possibly_sealed(self.encrypted_config_file, {
                    '_version': '2.0',
                    'data': secure_config,
                })
        except Exception as e:
            print(f"❌ Error saving secure config: {e}")
            return False
        self._invalidate_secure_cache()
        print("🔒 Saved secure configuration:")
        print(f"   📄 Public data: {self.config_file}")
        print(f"   🔐 Sensitive data: {self.encrypted_config_file}")
        return True

    def load_secure_config(self) -> dict[str, Any] | None:
        """
        Load both halves of the configuration.

        Returns:
            Complete configuration dictionary or None if failed
        """
        try:
            public_config = {}
            if os.path.exists(self.config_file):
                with open(self.config_file) as f:
                    public_config = json.load(f)

            secure_config = {}
            if os.path.exists(self.encrypted_config_file):
                stored = self._read_possibly_sealed(self.encrypted_config_file) or {}
                if stored.get('_encrypted'):
                    # Failing keeps the file: the config manager writes no
                    # sensitive settings while it could not read them.
                    raise RuntimeError(
                        f'{self.encrypted_config_file} is encrypted with a device key, which '
                        f'is not supported. Start v{LAST_DEVICE_KEY_VERSION} once to convert it, '
                        'or delete the file and enter the settings again')
                if isinstance(stored.get('data'), dict):
                    secure_config = stored['data']

            complete_config = {**public_config, **secure_config}

            self._clear_load_error()
            return complete_config

        except Exception as e:
            self._log_load_error(e)
            return None

    # Every reader reaches load_secure_config(), so while the sealed store is
    # unavailable an unfiltered print here produces dozens of identical lines a
    # minute - the journal for one 90-second window held more than thirty. The
    # message is worth having once; repeating it buries everything else.
    _last_load_error = None

    def _log_load_error(self, exc):
        """Report a load failure once per distinct cause."""
        if (message := str(exc)) == self._last_load_error:
            return
        self._last_load_error = message
        print(f"❌ Error loading secure config: {message}")

    def _clear_load_error(self):
        """Note recovery, so the next failure is reported again."""
        if self._last_load_error is not None:
            self._last_load_error = None
            print("🔓 Secure configuration readable again")
