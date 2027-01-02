"""Getting from a fresh process to a current image: the cached or placeholder
image first, then everything that needs the network in the background.
"""
from PIL import Image, ImageDraw, ImageFont
from services.installed_version import installed_version
from utils import network_gate
from utils.retired_cron import remove_retired_entries
import os
import threading
import time

_ORANGE = '#f7931a'


def _draw_centered(draw, text, y, font, fill, width):
    left, _, right, _ = draw.textbbox((0, 0), text, font=font)
    draw.text(((width - (right - left)) // 2, y), text, fill=fill, font=font)


class StartupMixin:
    """The steps between construction and a current image."""

    def _setup_instant_startup(self):
        """Have an image to show at once, and start everything slow in the background."""
        # Before the power-cycle check: a factory reset pushes the delivery
        # image itself and wins if both coincide.
        self._check_boot_refresh_marker()

        # Synchronously, so that the Wi-Fi profiles are deleted before the Wi-Fi
        # check below tries to connect to them.
        on_device = os.name != 'nt'
        factory_reset = on_device and self._check_power_cycle_reset()
        if factory_reset:
            self._execute_factory_reset()
            self._pending_boot_refresh = False

        if (not factory_reset and os.path.exists(self.current_image_path)
                and os.path.exists(self.current_eink_image_path)):
            cache_age = (time.time() - os.path.getmtime(self.current_image_path)) / 60
            print(f"💾 Found cached image (age: {cache_age:.1f} minutes)")
        else:
            print("💾 No cached image found - will create placeholder")
            self._create_placeholder_image()

        if on_device:
            self._close_network_gate_without_wifi()

        # In its own thread and first, so that the hotspot of a new device comes
        # up as fast as possible.
        threading.Thread(target=self._check_wifi_at_startup, daemon=True).start()
        threading.Timer(self.config.get("background_processing_delay", 0.5),
                        self._run_background_startup).start()
        print("🌐 Website is now ready!")

    def _close_network_gate_without_wifi(self):
        """Let requests fail at once while there is no route anywhere.

        Otherwise each would wait out a Tor timeout while the hotspot is being
        brought up.
        """
        try:
            if self._is_setup_mode_enabled():
                network_gate.set_offline(True, 'setup mode')
            elif self._has_saved_wifi_connections_on_disk() is False:
                network_gate.set_offline(True, 'no saved Wi-Fi')
        except Exception as e:
            print(f'⚠️ Could not determine network state at startup: {e}')

    def _check_wifi_at_startup(self):
        """Run the Wi-Fi check and signal its end, however it exits."""
        try:
            self._startup_wifi_check()
        finally:
            self._startup_wifi_check_done.set()

    def _bold_fonts(self, *sizes):
        """The bold font in these sizes, or Pillow's own if it cannot be read."""
        try:
            path = self.config.get("font_bold", "static/fonts/Roboto-Bold.ttf")
            return [ImageFont.truetype(path, size) for size in sizes]
        except OSError:
            return [ImageFont.load_default() for _ in sizes]

    def _create_placeholder_image(self):
        """Store a loading screen as the current web and e-ink image."""
        try:
            # Portrait canvas: the shorter side of the panel is the width.
            sides = self.config.get("display_width", 800), self.config.get("display_height", 480)
            width, height = min(sides), max(sides)
            if self.config.get("color_mode_dark", False):
                background, text, muted, faint = (46, 50, 78), (255, 255, 255), (160, 160, 160), (140, 140, 140)
            else:
                background, text, muted, faint = (255, 255, 255), (0, 0, 0), (128, 128, 128), (102, 102, 102)

            img = Image.new('RGB', (width, height), color=background)
            draw = ImageDraw.Draw(img)
            title_font, font = self._bold_fonts(32, 24)
            loading = self.translations.get("loading_bitcoin_data", "Loading Bitcoin data...")
            _draw_centered(draw, "mempaper", 120, title_font, text, width)
            _draw_centered(draw, loading, 180, font, muted, width)
            _draw_centered(draw, ". . . .", 220, font, _ORANGE, width)
            _draw_centered(draw, "Website ready • Background processing in progress",
                           height - 80, font, faint, width)

            self._publish_web_image(img)
            self._write_eink_image(img)
            print("💾 Created informative placeholder images for instant startup")

            self.image_is_current = False
            self.current_block_height = None
            self.current_block_hash = None
        except Exception as e:
            print(f"⚠️ Failed to create placeholder image: {e}")

    def _generate_placeholder_image(self):
        """A loading screen for a request that no image can be served for."""
        width, height = 480, 800
        text = "Loading Dashboard..."
        img = Image.new('RGB', (width, height), color='#667eea')
        draw = ImageDraw.Draw(img)
        font, = self._bold_fonts(48)
        _, top, _, bottom = draw.textbbox((0, 0), text, font=font)
        _draw_centered(draw, text, (height - (bottom - top)) // 2, font, 'white', width)
        return img

    def _run_background_startup(self):
        """Run heavy startup operations in background."""
        try:
            print("⚙️ Starting background initialization...")

            threading.Thread(target=self._run_dependency_health_check, name='dep-health-check', daemon=True).start()

            # Early, so that network failures can self-heal.
            self._start_wifi_recovery_monitor()
            self._start_webhook_site_listener()
            self._start_precache_updater()
            self._start_nostr_fetcher()
            remove_retired_entries()

            needs_recheck = self._reconcile_block_height_at_startup()

            try:
                self.block_monitor.sync_cache_to_current()
            except Exception as e:
                print(f"⚠️ Cache sync failed: {e}")

            if not self.config.get("skip_block_monitoring_on_startup", False):
                self.block_monitor.start_monitoring()
                reward_addresses = len(self.config.get("block_reward_addresses_table", []))
                if reward_addresses:
                    print(f"👁️ Block reward monitoring started for {reward_addresses} addresses")

            self._refresh_display_after_startup()

            if needs_recheck:
                threading.Thread(target=self._verify_block_height_once_online,
                                 daemon=True, name='startup-block-verify').start()

            # Has the version ready for the settings page after an update.
            try:
                installed_version()
            except Exception as e:
                print(f"⚠️ Could not determine the installed version: {e}")

            print("✅ Background initialization completed!")
        except Exception as e:
            print(f"⚠️ Background initialization failed: {e}")
            if self.socketio:
                self.socketio.emit('background_error', {
                    'message': f'Background processing failed: {e}',
                    'timestamp': time.time()
                })

    def _chain_tip(self):
        """The current block, or None if the mempool API cannot be reached.

        On a network failure get_current_block_info() answers with its fallback,
        height 0 and the genesis hash, which must not pass for a new block.
        """
        block = self.mempool_api.get_current_block_info()
        fallback = self.mempool_api.fallback_data
        return None if all(block.get(key) == fallback[key]
                           for key in ('block_height', 'block_hash')) else block

    def _adopt_block(self, block):
        """Make this the current block, which still has to be drawn."""
        self.current_block_height = block['block_height']
        self.current_block_hash = block['block_hash']
        self.image_is_current = False

    def _reconcile_block_height_at_startup(self):
        """Compare the cached block against the chain tip. Returns True if a recheck is owed."""
        cached = self.current_block_height
        try:
            tip = self._chain_tip()
            if tip is None:
                print("⚠️ [STARTUP] Could not verify current block (mempool API unreachable) — keeping cached image")
                if cached is not None:
                    self.image_is_current = True
                return True
            height = tip['block_height']
            if cached is None:
                # Without a block the first thing on the panel would be the
                # placeholder, which costs a refresh of its own.
                print(f"⚙️ [STARTUP] No prior cache — bootstrapping from current block {height}")
                self._adopt_block(tip)
            elif str(cached) != str(height):
                print(f"⚙️ [STARTUP] Block changed since last run: {cached} -> {height}")
                self._adopt_block(tip)
            else:
                print(f"[STARTUP] Block unchanged: {height} - cache is valid")
                self.image_is_current = True
            return False
        except Exception as e:
            print(f"[STARTUP] Failed to check current block: {e}")
            self.image_is_current = False
            return True

    def _verify_block_height_once_online(self):
        """Compare with the chain tip again, once the startup Wi-Fi check has resolved."""
        self._startup_wifi_check_done.wait(timeout=90)
        try:
            tip = self._chain_tip()
            if tip is None:
                print("⚠️ [STARTUP] Post-connectivity block check: mempool still unreachable — "
                      "the real-time websocket will catch up whenever the next block arrives")
                return
            cached, height = self.current_block_height, tip['block_height']
            if cached is not None and str(cached) != str(height):
                print(f"⚙️ [STARTUP] Post-connectivity check: block changed {cached} -> {height} — catching up")
                self._adopt_block(tip)
                self._generate_new_image(self.current_block_height, self.current_block_hash)
        except Exception as e:
            print(f"⚠️ [STARTUP] Post-connectivity block check failed: {e}")

    def _refresh_display_after_startup(self):
        """Regenerate a stale image, or push the one-shot boot refresh if it is already current."""
        if not self.image_is_current and self.current_block_height and self.current_block_hash:
            print(f"⚙️ Image outdated at startup — regenerating for block {self.current_block_height}...")
            self._generate_new_image(self.current_block_height, self.current_block_hash)
        elif (self._pending_boot_refresh
              and not self._onboarding_connected_active
              and os.path.exists(self.current_eink_image_path)
              # A start in the error state spends its first retry here, so a
              # reboot brings a recovered panel back straight away.
              and (self.e_ink_enabled or self._retry_display_in_error())):
            print("🔄 Pushing fast e-ink refresh after reboot/install...")
            self._push_eink_image()

        self._pending_boot_refresh = False
