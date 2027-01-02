"""What a changed setting calls for: a redraw, a refresh of the panel alone, a
new display worker, or dropping the cached data of a removed wallet.
"""
from lib.image_renderer import ImageRenderer
from managers.config_observer import get_async_cache_manager
from services.nostr import NOSTR_FETCH_KEYS
from utils.address_tables import labelled_addresses
from utils.privacy_utils import BitcoinPrivacyMasker
from utils.translations import translations_for
import os
import threading
import time

# What the web and e-ink images are drawn from. A change to one of these needs
# a full redraw.
_IMAGE_SETTINGS = (
    'display_width', 'display_height', 'e-ink-display-connected',
    'omni_device_name', 'block_height_area',
    'prioritize_large_scaled_meme',
    'show_btc_price_block', 'btc_price_currency',
    'show_bitaxe_block',
    'show_wallet_balances_block', 'wallet_balance_unit', 'wallet_balance_currency',
    'font_regular', 'font_bold', 'color_mode_dark',
    'moscow_time_unit',
    'hide_holiday_if_large_meme',
    'eink_dark_mode',
    'language', 'number_format',
    'fee_parameter',
    'show_donation_block', 'donation_display_mode',
)
# Colors, each with a light and a dark variant, and where they are drawn:
# 'always', on a 'holiday', or in the info block of that name. A color that is
# not on the current image needs no redraw.
_COLOR_SETTINGS = {
    'color_date_start': 'always', 'color_date_end': 'always', 'color_block_height': 'always',
    'color_holiday_start': 'holiday', 'color_holiday_end': 'holiday',
    'color_btc_price': 'price',
    'color_countdown': 'countdown',
    'color_halving': 'halving',
    'color_network': 'network',
    'color_difficulty': 'difficulty',
    'color_bitaxe_stats': 'bitaxe',
    'color_wallets': 'wallet',
    'color_donation': 'donation',
}
# Read when an image is picked, so a change needs no redraw.
_IMAGE_SOURCE_SETTINGS = ('memes_enabled', 'nostr_enabled', 'nostr_card_theme')


def _differs(old_config, new_config, settings):
    return any(old_config.get(key) != new_config.get(key) for key in settings)


class ConfigChangeMixin:
    """Applying a changed configuration to the running app."""

    def _cleanup_removed_wallet_caches(self, old_config, new_config):
        """Drop the cached data of wallets that were removed from the configuration."""
        try:
            table = "wallet_balance_addresses_with_comments"
            removed = (labelled_addresses(old_config.get(table)).keys()
                       - labelled_addresses(new_config.get(table)).keys())
            if not removed:
                return

            print(f"🧹 Cleaning up cache for {len(removed)} removed wallet address(es)")
            async_cache = get_async_cache_manager()
            for address in removed:
                print(f"   🗑️ Cleaning cache for: {BitcoinPrivacyMasker.mask_address(address)}")
                async_cache.invalidate_cache(address[:20])
            self.image_renderer.wallet_api.forget_optimized_balances(removed)
        except Exception as e:
            print(f"❌ Failed to cleanup removed wallet caches: {e}")

    def _stop_display_worker(self):
        """Stop the worker, waiting for a refresh in progress instead of cutting it off.

        Its exit handler frees the GPIO lines. The next refresh starts a new
        worker, which reads the configuration on its own.
        """
        def stop():
            with self._display_worker_lock:
                self._kill_display_worker(self._display_worker)

        threading.Thread(target=stop, daemon=True).start()

    def _reinitialize_after_config_change(self, old_config=None):
        """Reinitialize components after configuration changes."""
        self.translations = translations_for(self.config.get("language", "en"))

        # Only a change of the operator's switch touches the error state: saving
        # other settings leaves it, and its once-per-block retry, as they are.
        was_switched_on = self._display_switch
        self._display_switch = self.config.get("e-ink-display-connected", True)
        if self._display_switch != was_switched_on:
            # Switched on, the display starts out enabled, with three failures
            # before it would enter the error state. Switched off it gets no
            # refreshes and no retries, and keeps the last image it was given.
            self._last_display_error = None
            self._consecutive_display_failures = 0
            self._set_display_fault(None)
            if not self._display_switch:
                print("🖥️ e-Paper display switched off — releasing the panel")
                self._stop_display_worker()
        else:
            self.e_ink_enabled = bool(self._display_switch and not self._display_fault)

        # The worker loads the driver once, at its start.
        if old_config and _differs(old_config, self.config, ['omni_device_name']):
            print("🖥️ Display type changed — restarting display worker with new driver")
            self._stop_display_worker()

        # A setting that alters the image has already had its renderer built by
        # _on_config_change. Building one loads fonts and opens HTTP sessions,
        # so it is only done for settings that path leaves alone.
        if self.image_renderer.config != self.config:
            self.image_renderer = ImageRenderer(self.config, self.translations)

        self._init_api_clients()

    def _on_config_file_changed(self, _new_config=None):
        """Handle configuration file changes (external edits)."""
        print("📝 Configuration file changed externally - reloading...")

        # Taken first: _on_config_change adopts the new config, and everything
        # after it still has to compare against the one being replaced.
        old_config = dict(self.config)
        # A snapshot, not the manager's own dict: that one is edited in place, and
        # a renderer holding it could not be told apart from an up-to-date one.
        self._on_config_change(self.config_manager.get_current_config())

        self.config = self.config_manager.get_current_config()
        self.auth_manager.config = self.config

        # Clean up cache for removed wallet addresses before reinitializing
        self._cleanup_removed_wallet_caches(old_config, self.config)

        self._reinitialize_after_config_change(old_config)

        try:
            if self.socketio:
                self.socketio.emit('config_reloaded', {
                    'message': 'Configuration reloaded from file',
                    'timestamp': int(time.time() * 1000)
                })
                print("📡 Web clients notified of configuration reload")
            else:
                print("⚙️ SocketIO disabled - skipping web client notification")
        except Exception as e:
            print(f"⚠️ Failed to notify web clients: {e}")

    def _on_config_change(self, new_config):
        """
        Handle configuration changes that affect image rendering.
        Triggers immediate image regeneration with cached meme for visual settings.
        """
        print("🔧 Configuration change detected, checking if image refresh needed...")

        old_config = self.config

        if old_config.get("webhook_relay_ws_url") != new_config.get("webhook_relay_ws_url"):
            print("⚡ webhook relay URL changed — restarting listener")
            self._restart_webhook_site_listener()

        if changed_settings := self._image_affecting_changes(old_config, new_config):
            print(f"⚙️ Settings changed ({', '.join(changed_settings)}) — triggering image refresh")
            self._apply_config_image_refresh(new_config, changed_settings)
        elif _differs(old_config, new_config, ['opsec_mode_enabled']):
            # The web image shows the real data in both modes and stays as it is.
            opsec_enabled = new_config.get('opsec_mode_enabled', False)
            print(f"🔒 OPSec mode {'enabled' if opsec_enabled else 'disabled'} — refreshing e-ink only...")
            self.config = new_config
            self.image_renderer = ImageRenderer(self.config, self.translations)
            # The waiting pre-render shows the other mode. Dropping it here,
            # rather than leaving the next block to notice the mismatch, keeps
            # the full re-render off the moment the block lands.
            self._invalidate_prerender()
            threading.Thread(
                target=self._refresh_eink_for_opsec_toggle,
                args=(opsec_enabled,),
                daemon=True
            ).start()
        else:
            self.config = new_config
            print("📝 Configuration updated (no image refresh required)")

        # In the background: a new address takes mempool API calls of many
        # seconds each, which must not hold up the HTTP response.
        threading.Thread(
            target=self._check_block_reward_address_changes,
            args=(old_config, new_config),
            daemon=True,
        ).start()

        # Its schedule may have changed.
        self._reschedule_auto_update()

        if _differs(old_config, new_config, NOSTR_FETCH_KEYS):
            self.trigger_nostr_fetch()

        # A renderer that was not rebuilt above still holds the old config, and
        # a meme chosen for the next block may come from the source that was
        # just switched off.
        if _differs(old_config, new_config, _IMAGE_SOURCE_SETTINGS):
            for key in _IMAGE_SOURCE_SETTINGS:
                self.image_renderer.config[key] = new_config.get(key)
            self._drop_preselection()
            self._prerender_choice = None

    def _drop_preselection(self):
        """Forget the meme and info blocks chosen for the next render."""
        with self._precache['lock']:
            self._precache['next_meme_path'] = None
            self._precache['selected_block_types'] = None

    def _image_affecting_changes(self, old_config, new_config):
        """The settings that changed and actually alter what gets drawn."""
        def changed(setting):
            # A value that is gone was a default filled in at runtime and not
            # stored in config.json, rather than a change by the user.
            old_value, new_value = old_config.get(setting), new_config.get(setting)
            return old_value != new_value and (old_value is None or new_value is not None)

        visible = {'always', *self.displayed_info_blocks}
        if self.image_renderer.get_today_btc_holiday():
            visible.add('holiday')
        drawn_colors = (f'{color}_{mode}' for color, where in _COLOR_SETTINGS.items()
                        if where in visible for mode in ('light', 'dark'))
        return [setting for setting in (*_IMAGE_SETTINGS, *drawn_colors) if changed(setting)]

    def _apply_config_image_refresh(self, new_config, changed_settings):
        """Adopt the new config and kick off the regeneration it calls for."""
        self.config = new_config

        if 'language' in changed_settings:
            lang = new_config.get("language", "en")
            self.translations = translations_for(lang)
            print(f"🌐 Updated translations to language: {lang}")

        self.image_renderer = ImageRenderer(self.config, self.translations)

        # The image has to be redrawn although it shows the current block.
        self.image_is_current = False

        if 'prioritize_large_scaled_meme' in changed_settings:
            print("🎭 prioritize_large_scaled_meme toggled — forcing current + next image refresh")
            self._drop_preselection()
            # Now, so that the next pre-render already uses the new layout.
            try:
                self._update_precache_data()
            except Exception as e:
                print(f"⚠️ Failed to refresh pre-cache after layout toggle: {e}")

        self._invalidate_prerender()

        # In the background, so that saving the settings does not wait for it.
        if (self.current_block_height and self.current_block_hash
                and self.current_meme_path and os.path.exists(self.current_meme_path)):
            threading.Thread(target=self._regenerate_image_with_cached_meme, daemon=True).start()
        else:
            print("💾 No cached meme available, starting full background generation...")
            threading.Thread(
                target=self._background_image_generation,
                kwargs={"force_eink": True, "use_cached_block": True},
                daemon=True
            ).start()

    def _check_block_reward_address_changes(self, old_config, new_config):
        """Follow the block reward addresses of the new configuration."""
        try:
            old, new = (labelled_addresses(config.get("block_reward_addresses_table")).keys()
                        for config in (old_config, new_config))
            if old == new:
                return
            for text, addresses in (("➕ New block reward addresses detected", new - old),
                                    ("➖ Removed block reward addresses", old - new)):
                if addresses:
                    print(f"{text}: {', '.join(map(BitcoinPrivacyMasker.mask_address, addresses))}")
            if self.block_monitor:
                self.block_monitor._update_monitored_addresses()
                print("✅ Block reward cache updated with new address list")
        except Exception as e:
            print(f"⚠️ Error checking block reward address changes: {e}")

    def _refresh_eink_for_opsec_toggle(self, opsec_enabled):
        """
        Refresh the panel alone when opsec mode is toggled.

        - Enabled:  draws a cover photo and pushes it.
        - Disabled: re-renders the dashboard for the panel.

        Either way the web image is left alone: it shows the real data in both
        modes, and no block has arrived to change what it says.
        """
        if not self.e_ink_enabled:
            print("🖥️ E-ink not connected — skipping opsec display refresh")
            return

        try:
            if not opsec_enabled:
                # The dashboard goes back through the normal e-ink pipeline.
                # Converting the web image with convert_to_7color instead gives
                # wrong colors, because that image was rendered for a full RGB
                # display. That call saves the image, pushes it to the panel and
                # rebuilds the pre-render, so there is nothing left to do here.
                print("🔓 OPSec disabled — re-rendering dashboard for e-ink")
                if self.current_block_height and self.current_block_hash:
                    threading.Thread(
                        target=self._regenerate_image_with_cached_meme,
                        daemon=True
                    ).start()
                return

            # With no cover to show this comes back blank rather than None.
            # Putting the dashboard back would be the one thing OPSec is on to
            # prevent, so an empty cover folder leaves the panel blank.
            eink_img = self.image_renderer.render_opsec_eink_image()
            print("🔒 OPSec e-ink image rendered")

            self._write_eink_image(eink_img)

            self._display_on_epaper_async(self._eink_worker_path(), self.current_block_height, self.current_block_hash)

            # Rebuild the next-block image for the mode now in force, so the
            # block is served from the cache instead of waiting on a render.
            threading.Thread(target=self._prerender_next_block, daemon=True).start()

        except Exception as e:
            print(f"❌ Error in opsec e-ink refresh: {e}")
