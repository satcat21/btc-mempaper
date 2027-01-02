"""
Configuration Manager Module

Handles loading, saving, and validation of configuration settings
for the mempaper application with web interface support, dynamic reloading,
and optional encryption for sensitive data.
"""

import json
import logging
import os
import threading
from typing import Any
from collections.abc import Callable

from utils.atomic_io import atomic_write_json
from utils.technical_config import MEMPOOL_DEFAULT_ONION

from managers.secure_config_manager import SecureConfigManager, migrate_legacy_filenames
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer


class ConfigFileHandler(FileSystemEventHandler):
    """Reloads the configuration once its file has stopped changing."""

    DEBOUNCE_SECONDS = 1.0

    def __init__(self, config_manager):
        super().__init__()
        self._config_manager = config_manager
        self._path = os.path.abspath(config_manager.config_path)
        self._lock = threading.Lock()
        self._timer = None

    def on_modified(self, event):
        """Start the countdown to a reload, or start it over."""
        if event.is_directory or os.path.abspath(event.src_path) != self._path:
            return
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.DEBOUNCE_SECONDS, self._config_manager._reload_config_from_file)
            self._timer.start()


class ConfigManager:
    """Manages application configuration with validation, web interface support, and dynamic reloading."""

    def __init__(self, config_path="config/config.json"):
        """
        Load the configuration and watch its file for changes.

        Args:
            config_path (str): Path to configuration file
        """
        self.config_path = config_path

        # Renames the old .secure.json files, before anything opens them.
        try:
            migrate_legacy_filenames()
        except Exception as e:
            print(f"⚠️ Legacy filename migration skipped: {e}")

        self.secure_manager = SecureConfigManager(self.config_path)
        # The sensitive settings that the last save could not write, by name.
        self.last_skipped_sensitive = []
        self.config = self.load_config()

        # Only rewrites a file that an old version has encrypted.
        try:
            self.secure_manager.migrate_encrypted_to_plaintext()
        except Exception as e:
            print(f"⚠️ Secure config migration skipped: {e}")

        self.config_lock = threading.RLock()  # Thread-safe config access
        self.change_callbacks = []  # List of callbacks to call when config changes
        self.file_observer = None

        if self.config.get("disable_config_file_watching", False):
            print("⚙️ Config file watching disabled")
        else:
            self.start_file_watching()

    def add_change_callback(self, callback: Callable[[dict[str, Any]], None]):
        """
        Add a callback function to be called when configuration changes.

        Args:
            callback: Function that accepts the new config dict as parameter
        """
        self.change_callbacks.append(callback)

    def start_file_watching(self):
        """Start watching the config file for changes."""
        try:
            self.file_observer = Observer()
            event_handler = ConfigFileHandler(self)

            watch_dir = os.path.dirname(os.path.abspath(self.config_path)) or "."
            self.file_observer.schedule(event_handler, watch_dir, recursive=False)
            self.file_observer.start()

        except Exception as e:
            print(f"⚠ Could not start file watching: {e}")
            self.file_observer = None

    def stop_file_watching(self):
        """Stop watching the config file."""
        if self.file_observer:
            self.file_observer.stop()
            self.file_observer.join()
            self.file_observer = None
            logging.getLogger(__name__).debug("Config file watching stopped")

    def _reload_config_from_file(self):
        """Reload configuration from file and notify callbacks."""
        try:
            with self.config_lock:
                old_config = self.config.copy()
                new_config = self.load_config()

                if new_config != old_config:
                    self.config = new_config
                    print("⚙️ Configuration reloaded from file")

                    self._notify_change_callbacks(new_config)

        except Exception as e:
            print(f"❌ Error reloading config: {e}")

    def _notify_change_callbacks(self, new_config: dict[str, Any]):
        """Notify all registered callbacks about config changes."""
        for callback in self.change_callbacks:
            try:
                callback(new_config)
            except Exception as e:
                print(f"❌ Error in config change callback {callback.__name__}: {e}")

    def get_current_config(self) -> dict[str, Any]:
        """Get current configuration (thread-safe), including secure fields for web interface."""
        with self.config_lock:
            merged_config = self.config.copy()

            # Merge secure config if available. The cached accessor skips the
            # re-read and decrypt while the files are untouched: this runs
            # several times per outgoing HTTP request via the mempool helpers
            # in block_monitor and block_reward_cache.
            try:
                merged_config.update(self.secure_manager.get_sensitive_fields_cached() or {})
            except Exception as e:
                logging.warning(f"Could not load secure config for web interface: {e}")

            return merged_config

    def get(self, key: str, default: Any = None) -> Any:
        """
        Get a configuration value by key (thread-safe).

        Args:
            key: Configuration key to retrieve
            default: Default value if key not found

        Returns:
            Configuration value or default (with fallback to default config)
        """
        with self.config_lock:
            if key in self.config:
                return self.config[key]
            return self.get_default_config().get(key, default)

    def set(self, key: str, value: Any) -> None:
        """
        Set a configuration value by key (thread-safe).

        Args:
            key: Configuration key to set
            value: Value to set
        """
        with self.config_lock:
            self.config[key] = value

    def remove(self, key: str) -> None:
        """
        Remove a configuration key (thread-safe).

        Args:
            key: Configuration key to remove
        """
        with self.config_lock:
            if key in self.config:
                del self.config[key]

    def load_config(self) -> dict[str, Any]:
        """Load both config files over the defaults.

        Sets _sensitive_loaded to whether the secure file could be read. If it
        could not, for example because it is sealed, the sensitive settings stay
        at their empty defaults, and save_config refuses to write those over the
        real wallet addresses, admin users and mempool password.
        """
        merged_config = self.get_default_config()
        try:
            with open(self.config_path, encoding='utf-8') as f:
                merged_config.update(json.load(f) or {})
        except FileNotFoundError:
            print(f"⚠ Config file not found: {self.config_path}")
        except json.JSONDecodeError as e:
            print(f"❌ Invalid JSON in config file: {e}")

        secure_config = self.secure_manager.load_secure_config()
        self._sensitive_loaded = secure_config is not None
        if secure_config is not None:
            merged_config.update({key: value for key, value in secure_config.items()
                                  if key in self.secure_manager.sensitive_fields})
        else:
            print(f"📝 Configuration loaded: {len(merged_config)} fields")
        return merged_config

    def get_default_config(self) -> dict[str, Any]:
        """
        Get default configuration settings.

        What each setting does, and which values it accepts, is documented for
        the operator in docs/CONFIG_REFERENCE.md — not repeated here, where it
        would go stale unseen. Comments below explain only why a default is
        what it is, for the next person changing one.

        Note that these are not the only defaults: fields defined in
        config_schema.py carry their own, which is where the color keys and
        the select fields get theirs.

        Returns:
            Dict containing default configuration
        """
        return {
            "language": "en",
            "number_format": "eu",
            "prioritize_large_scaled_meme": True,
            "mempool_is_private": False,
            # Wallet scanning. The gap limit is the stopping rule: a scan ends
            # once this many consecutive addresses have no balance and never
            # had one. Bootstrap expansion overrides it only while no used
            # address has been seen at all, so a wallet whose first addresses
            # were skipped is still found; its ceiling bounds that search.
            "xpub_enable_gap_limit": True,
            "xpub_gap_limit_last_n": 20,
            "xpub_gap_limit_increment": 20,
            "xpub_enable_bootstrap_search": True,
            "xpub_bootstrap_max_addresses": 200,
            "xpub_bootstrap_increment": 20,
            # Hours an address with no history may be taken as still unused
            # before the usage probe asks about it again.
            "xpub_unused_address_ttl_hours": 72,
            # How many wallet addresses to have a self-hosted mempool push
            # activity for. Capped by MAX_TRACKED_ADDRESSES on the instance
            # itself; the rest are followed by polling. Never sent to an
            # instance that is not marked private.
            "mempool_max_tracked_addresses": 100,
            # A delivered or reset device reaches mempool over Tor, through the
            # official hidden service: no clearnet request ever names the
            # device's IP alongside the addresses it is watching.
            "mempool_host": MEMPOOL_DEFAULT_ONION,
            "mempool_rest_port": 80,
            "mempool_ws_port": 80,
            "mempool_ws_path": "/api/v1/ws",
            "mempool_use_https": False,   # hidden services carry their own encryption
            "mempool_verify_ssl": True,
            "mempool_use_tor": True,
            "mempool_use_https_clearnet": True,
            "mempool_rest_port_clearnet": 443,
            "mempool_ws_port_clearnet": 443,
            "mempool_rest_port_tor": 80,
            "mempool_ws_port_tor": 80,
            "tor_socks_host": "127.0.0.1",
            "tor_socks_port": 9050,
            # Off by default: the last rung of the Tor recovery ladder needs a
            # sudoers rule the installer does not write. See utils/tor_recovery.
            "tor_auto_restart": True,
            # Recovering a wedged e-ink panel: see services/display_worker.
            "eink_auto_reboot": True,
            "mempool_username": "",
            "mempool_password": "",

            # Tuned for a single-core Pi Zero: long enough to keep API traffic
            # and CPU low, short enough that a rendered image is never
            # meaningfully out of date. The two max-age values sit below the
            # update interval on purpose, so a render occasionally refreshes
            # ahead of the background loop — a fresh image is worth more than
            # a saved request.
            "precache_update_interval_seconds": 300,
            "precache_render_max_age_seconds": 120,
            "precache_fee_max_age_seconds": 90,
            # Every miner reporting offline may just mean the LAN was not up
            # yet, so that reading is retried sooner than a normal cycle.
            "bitaxe_offline_retry_seconds": 30,
            # Debounced to limit SD card wear.
            "cache_metadata_write_interval_seconds": 300,
            "fee_parameter": "minimumFee",
            "display_width": 800,
            "display_height": 480,
            "e-ink-display-connected": True,
            "omni_device_name": "epd7in3f",
            "public_dashboard": False,
            # --- Info blocks ---
            "show_btc_price_block": True,
            "btc_price_currency": "USD",
            # --- Countdown block (BTC supply scarcity) ---
            "show_countdown_block": True,
            "color_date_start_light": "#1c82c0",
            "color_date_start_dark": "#4FC3F7",
            "color_date_end_light": "#c040a8",
            "color_date_end_dark": "#BA68C8",
            "color_holiday_start_light": "#D17300",
            "color_holiday_start_dark": "#F7931A",
            "color_holiday_end_light": "#C62828",
            "color_holiday_end_dark": "#FF6F6F",
            "color_btc_price_light": "#147A38",
            "color_btc_price_dark": "#22C55E",
            "color_bitaxe_stats_light": "#8C6D0F",
            "color_bitaxe_stats_dark": "#FFC400",
            "color_wallets_light": "#00838F",
            "color_wallets_dark": "#00BCD4",
            "color_block_height_light": "#545454",
            "color_block_height_dark": "#919191",
            "color_countdown_light": "#C62828",
            "color_countdown_dark": "#F02D2D",
            # --- Halving block ---
            "show_halving_block": True,
            "color_halving_light": "#1565C0",
            "color_halving_dark": "#2979FF",
            # --- Network block (global hashrate + difficulty) ---
            "show_network_block": True,
            "color_network_light": "#6A1B9A",
            "color_network_dark": "#B23CE8",
            # --- Difficulty adjustment block (blocks to retarget + change) ---
            "show_difficulty_block": True,
            "color_difficulty_light": "#00796B",
            "color_difficulty_dark": "#4DB6AC",
            "show_bitaxe_block": False,
            "bitaxe_display_mode": "blocks",
            "bitaxe_miner_table": [],
            "block_reward_addresses_table": [],
            "show_wallet_balances_block": False,
            "wallet_balance_addresses_with_comments": [],
            "wallet_balance_unit": "sats",
            "wallet_balance_currency": "EUR",
            "color_mode_dark": False,
            "eink_dark_mode": False,
            "tang_enabled": False,
            "tang_url": "",
            "tang_thumbprint": "",

            "opsec_mode_enabled": False,
            # Turn the meme library off to show only Nostr images.
            "memes_enabled": True,
            # --- Nostr images ---
            "nostr_enabled": False,
            "nostr_accounts": [],
            "nostr_relays": [],
            # On by default: the relays would otherwise learn which accounts
            # this IP follows.
            "nostr_use_tor": True,
            "nostr_card_theme": "light",
            "nostr_pool_minutes": 60,
            # Relays push new posts over an open connection; polling drops to
            # a half-hourly catch-up while that works.
            "nostr_live": True,
            # A wall display should not surprise anyone: posts their author
            # marked sensitive (NIP-36) stay off it unless asked for.
            "nostr_skip_sensitive": True,
            "nostr_max_per_account": 3,
            # --- Donation block ---
            "show_donation_block": False,
            "donation_display_mode": "latest",
            "webhook_relay_ws_url": "",
            "color_donation_light": "#B35C00",
            "color_donation_dark": "#F7931A",
            # --- Auto Update ---
            "auto_update_enabled": False,
            "auto_update_time": "05:00",
            "auto_update_days": ["mon", "wed", "fri"],
        }

    # Sensitive keys named the way an operator would recognise them, for the
    # message shown when a save could not include them.
    SENSITIVE_FIELD_LABELS = {
        'wallet_balance_addresses_with_comments': 'Wallet addresses and xpubs',
        'block_reward_addresses_table': 'Block reward addresses',
        'admin_users': 'Admin users',
        'admin_password_hash': 'Admin password',
        'secret_key': 'Session signing key',
        'mempool_username': 'Mempool username',
        'mempool_password': 'Mempool password',
    }

    def _save_public_only(self, config_to_save: dict[str, Any]) -> bool:
        """Write the non-sensitive settings, leaving the sealed file untouched.

        For when the sensitive half cannot be read or written. Records which
        sensitive settings the caller tried to change and could not, in
        last_skipped_sensitive, so the UI can name them rather than claiming
        everything was saved.
        """
        sensitive = self.secure_manager.sensitive_fields
        # The form posts every field, so comparing against the copy in memory
        # distinguishes a real edit from a field that merely came along.
        self.last_skipped_sensitive = [
            self.SENSITIVE_FIELD_LABELS.get(key, key) for key in sorted(sensitive)
            if key in config_to_save and config_to_save[key] != self.config.get(key)]

        try:
            public_config = {k: v for k, v in self.validate_config(config_to_save).items()
                             if k not in sensitive}
            atomic_write_json(self.config_path, public_config, indent=2)
            with self.config_lock:
                # The sensitive settings stay as they are in memory. With the
                # posted values the app would act as though an unsaved edit had
                # been saved.
                self.config = {**self.config, **public_config}
        except Exception as e:
            print(f"❌ Failed to save general settings: {e}")
            return False

        if self.last_skipped_sensitive:
            print("⚠️ Saved general settings only — the sealed store is unavailable, so these "
                  "were left unchanged: " + ", ".join(self.last_skipped_sensitive))
        else:
            print("✅ Saved general settings (sealed store unavailable, "
                  "nothing sensitive was being changed)")
        return True

    def save_config(self, config: dict[str, Any] | None = None) -> bool:
        """
        Validate and save the configuration.

        If the sensitive settings cannot be written, the others still are, and
        last_skipped_sensitive names the edits that were dropped. The sensitive
        ones never go to the public file instead, which is not sealed.

        Args:
            config: Configuration to save (uses current config if None)

        Returns:
            bool: True if successful, False otherwise
        """
        config_to_save = config if config is not None else self.config
        self.last_skipped_sensitive = []
        # Sensitive settings that could not be read are at their empty defaults,
        # so writing them would replace the real ones with nothing.
        if not self._sensitive_loaded:
            return self._save_public_only(config_to_save)

        try:
            validated_config = self.validate_config(config_to_save)
        except Exception as e:
            print(f"❌ Failed to save configuration: {e}")
            return False
        if not self.secure_manager.save_secure_config(validated_config):
            return self._save_public_only(config_to_save)
        with self.config_lock:
            self.config = validated_config
        print("✅ Secure configuration saved")
        return True

    def validate_config(self, config: dict[str, Any]):
        """Delegates to managers.config_validation."""
        from managers.config_validation import validate_config as _impl
        return _impl(self, config)

    def get_config_schema(self, translations: dict[str, str] | None=None):
        """Delegates to managers.config_schema."""
        from managers.config_schema import get_config_schema as _impl
        return _impl(self, translations)

    def get_categories(self, translations: dict[str, str] | None = None) -> list[dict[str, str]]:
        """
        Get configuration categories for organized display.

        Args:
            translations (Dict): Translation dictionary for current language

        Returns:
            List of category definitions
        """
        t = translations or {}
        return [
            {"id": "general",          "_lk": "general_settings",  "label": t.get("general_settings",  "General Settings"),    "icon": "/static/icons/settings.svg"},
            {"id": "mempool",          "_lk": "mempool_settings",  "label": t.get("mempool_settings",  "Mempool"),             "icon": "/static/icons/bottom_drawer.svg"},
            {"id": "eink_display",     "_lk": "eink_display",      "label": t.get("eink_display",      "E-Ink Display"),       "icon": "/static/icons/photo_frame.svg"},
            {"id": "theming",          "_lk": "theming_settings",  "label": t.get("theming_settings",  "Theming"),            "icon": "/static/icons/theme.svg"},
            {"id": "price_stats",      "_lk": "price_stats",       "label": t.get("price_stats",       "Price Stats"),         "icon": "/static/icons/price.svg"},
            {"id": "countdown",        "_lk": "countdown_settings","label": t.get("countdown_settings","Countdown"),           "icon": "/static/icons/countdown.svg"},
            {"id": "halving",          "_lk": "halving_settings",  "label": t.get("halving_settings",  "Halving"),             "icon": "/static/icons/halving.svg"},
            {"id": "network_stats",    "_lk": "network_settings",  "label": t.get("network_settings",  "Network"),             "icon": "/static/icons/network.svg"},
            {"id": "difficulty",       "_lk": "difficulty_settings","label": t.get("difficulty_settings","Retarget"),          "icon": "/static/icons/difficulty.svg"},
            {"id": "wallet_monitoring","_lk": "wallet_monitoring", "label": t.get("wallet_monitoring", "Wallet Monitoring"),   "icon": "/static/icons/wallet.svg"},
            {"id": "bitaxe_stats",     "_lk": "bitaxe_stats",      "label": t.get("bitaxe_stats",      "Bitaxe Stats"),        "icon": "/static/icons/bitaxe.svg"},
            {"id": "donation",         "_lk": "donation_settings", "label": t.get("donation_settings", "Lightning Donation"),  "icon": "/static/icons/donation.svg"},
            {"id": "meme_management",  "_lk": "meme_management",   "label": t.get("meme_management",   "Meme Management"),     "icon": "/static/icons/mood.svg"},
            {"id": "nostr",            "_lk": "nostr_settings",    "label": t.get("nostr_settings",    "Nostr Images"),        "icon": "/static/icons/nostr.svg"},
            {"id": "opsec",            "_lk": "opsec_settings",    "label": t.get("opsec_settings",    "OPSec"),               "icon": "/static/icons/opsec.svg"},
            {"id": "wifi",             "_lk": "wifi_settings",     "label": t.get("wifi_settings",     "WiFi"),                "icon": "/static/icons/wifi.svg"},
            {"id": "updates",          "_lk": "updates_settings",  "label": t.get("updates_settings",  "Updates"),             "icon": "/static/icons/update.svg"},
        ]
