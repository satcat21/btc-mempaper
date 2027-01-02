"""The mempaper application: it owns the web server, the renderer and the block
monitor, and decides what happens when a block arrives. The behaviour of each
other area is in the mixins of the services package.
"""

import _thread
import logging
import os
import queue
import secrets
import signal
import threading
import time
import traceback
import requests
import urllib3
from flask import Flask
from flask_compress import Compress
from flask_socketio import SocketIO

from utils import network_gate
# Before anything that opens connections is imported.
network_gate.install()
# No version in the User-Agent of outgoing requests, for privacy.
requests.utils.default_user_agent = lambda *_args, **_kw: "python-requests"

from lib.block_monitor import initialize_block_monitor
from lib.image_renderer import ImageRenderer
from lib.mempool_api import MempoolAPI
from lib.wallet_balance_api import add_scan_progress_listener
from managers.auth_manager import AuthManager, SchemeAwareSessionInterface, _is_local_hop
from managers.config_manager import ConfigManager
from managers.unified_secure_cache import get_unified_cache
from services.caching import CachingMixin, empty_precache
from services.config_changes import ConfigChangeMixin
from services.dependency_health import DependencyHealthMixin
from services.display_worker import DisplayWorkerMixin
from services.donations import DonationsMixin
from services.image_store import ImageStoreMixin
from services.live_events import LiveEventsMixin
from services.nostr import NostrMixin
from services.prerender import PrerenderMixin, empty_prerender
from services.recovery import RecoveryMixin
from services.sealing import SealingMixin
from services.startup import StartupMixin
from services.updates import UpdateSchedulerMixin
from services.wifi import WifiHotspotMixin
from utils.security_config import SecurityConfig
from utils.tor_recovery import tor_recovery
from utils.translations import translations_for

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

_MAX_UPLOAD_BYTES = 15 * 1024 * 1024
_RENDER_ATTEMPTS = 3


def _first_forwarded(value, fallback):
    """The first entry of a forwarded header, which is the one the client used."""
    return (value or '').split(',')[0].strip() or fallback


def _socket_origin_allowed(origin, environ=None):
    """Whether a socket may be opened from this origin.

    Accepts the origin this process is serving, and the one a reverse proxy on
    your own network is serving on its behalf. The forwarded headers are
    believed only from a local peer and only ever to allow, which is the same
    bargain request_is_https() makes for the session cookie: anyone on the
    internet can put whatever they like in X-Forwarded-Proto.
    """
    if not origin:
        return True
    env = environ or {}
    host = env.get('HTTP_HOST', '')
    scheme = env.get('wsgi.url_scheme', 'http')
    if host and origin == f"{scheme}://{host}":
        return True
    if not _is_local_hop(env.get('REMOTE_ADDR', '')):
        return False
    proto = _first_forwarded(env.get('HTTP_X_FORWARDED_PROTO'), scheme)
    host = _first_forwarded(env.get('HTTP_X_FORWARDED_HOST'), host)
    return bool(host) and origin == f"{proto}://{host}"


class MempaperApp(StartupMixin, WifiHotspotMixin, DonationsMixin, RecoveryMixin,
                  DisplayWorkerMixin, CachingMixin, PrerenderMixin, ImageStoreMixin,
                  SealingMixin, ConfigChangeMixin, LiveEventsMixin, NostrMixin,
                  UpdateSchedulerMixin, DependencyHealthMixin):
    """Main application class that coordinates all components."""

    def __init__(self, config_path="config/config.json"):
        os.makedirs("config", exist_ok=True)
        os.makedirs("cache", exist_ok=True)

        # Present while the setup hotspot is up. Also written by
        # delivery_state.py before shipping.
        self.setup_mode_flag_path = os.path.join("cache", "setup_mode.json")
        self._startup_timestamp = time.time()

        # Wi-Fi recovery state (runtime fallback into setup mode after sustained outage)
        self._wifi_disconnect_since = None
        self._wifi_last_reconnect_try = 0
        self._wifi_reconnect_attempts = 0
        self._wifi_last_setup_probe_try = 0
        self._wifi_setup_probe_failures = 0
        self._wifi_recovery_thread_started = False
        # Last known result of _has_saved_wifi_connections(); updated on every
        # successful nmcli read.  Avoids falsely treating a busy/transitioning NM
        # as "no saved networks" during a disconnect event.
        self._saved_wifi_known = None
        # Set to True after user submits credentials so recovery monitor probes immediately
        self._wifi_connect_pending = False
        # Signaled when _startup_wifi_check() finishes (success or failure), so the
        # recovery monitor's startup grace can end early instead of always waiting
        # its full fixed timeout even when the hotspot came up in a few seconds.
        self._startup_wifi_check_done = threading.Event()
        # Set for the duration of apply_wifi_credentials_background() so the recovery
        # monitor doesn't race it — both threads independently manage the hotspot
        # lifecycle, and without this the monitor can unmanage/re-manage wlan0 or
        # restart hostapd/dnsmasq mid-connect-attempt, emptying NM's scan cache right
        # before 'nmcli device wifi connect' runs ("No network with SSID ... found").
        self._manual_wifi_connect_in_progress = False
        # Set to True once the hotspot onboarding screen has been shown; prevents re-renders
        # every time the recovery monitor restores the hotspot after a failed probe.
        self._onboarding_hotspot_screen_shown = False
        # True while the connected onboarding screen is displayed on e-ink (suppresses other e-ink updates)
        self._onboarding_connected_active = False
        # Timestamp of the last time iw reported a station associated to our AP.
        # Used to suppress probes for a grace window after the phone screen goes off.
        self._last_ap_station_seen_ts = 0.0
        self._active_hotspot_interface = None  # set when hotspot is up, used to remove INPUT rule on teardown
        # Backoff state for restarting just the captive-portal dnsmasq when it
        # dies but the NM hotspot connection itself is still up.
        self._last_captive_reinit_try = 0.0
        self._captive_reinit_failures = 0

        self.config_manager = ConfigManager(config_path)
        self.config = self.config_manager.get_current_config()

        self._init_app_components()

    def _init_flask_app(self):
        """Initialize Flask application and configure it."""
        self.app = Flask(__name__, static_folder="static")
        Compress(self.app)
        self.app.secret_key = SecurityConfig.get_secret_key_from_env_or_generate()
        self.app.config.update(
            PERMANENT_SESSION_LIFETIME=SecurityConfig.SESSION_TIMEOUT,
            SESSION_COOKIE_HTTPONLY=True,
            SESSION_COOKIE_SAMESITE='Strict',
            SESSION_COOKIE_PATH='/',
            MAX_CONTENT_LENGTH=_MAX_UPLOAD_BYTES,
        )
        # Marks the session cookie Secure on exactly the requests that arrived
        # over TLS. The same device is reached as http://<ip> on the LAN and as
        # https://<domain> through a proxy, and one fixed answer is wrong for
        # one of them.
        self.app.session_interface = SchemeAwareSessionInterface()

        @self.app.template_filter('inline_css')
        def inline_css_filter(filename):
            """Read a CSS file (from dist/ if available) and return content safe to inline.
            Font paths are rewritten from '../fonts/' to 'static/fonts/' for inline use."""
            dist = os.path.join('static', 'css', 'dist', filename)
            src  = os.path.join('static', 'css', filename)
            path = dist if os.path.exists(dist) else src
            try:
                with open(path, encoding='utf-8') as f:
                    return f.read().replace("url('../fonts/", "url('static/fonts/")
            except OSError:
                return ''

    def _init_socketio(self):
        """Create the Socket.IO server, unless the config leaves it out."""
        if self.config.get("skip_socketio_on_startup", False):
            print("⚙️ Skipping SocketIO initialization for faster startup")
            self.socketio = None
            return
        is_production = os.getenv('FLASK_ENV') == 'production' or os.getenv('GUNICORN_CMD_ARGS') is not None
        async_mode = "gevent" if is_production else "threading"
        print(f"🚀 SocketIO async mode: {async_mode} ({'production' if is_production else 'development'})")

        # Errors only: the routine chatter is noise on a device that reconnects
        # whenever a browser tab sleeps, but a refused connection is reported as
        # an error and nowhere else.
        for name in ('engineio', 'engineio.server', 'socketio', 'socketio.server'):
            logging.getLogger(name).setLevel(logging.ERROR)

        self.socketio = SocketIO(
            self.app,
            # Same origin only, but worked out by the app: Engine.IO compares
            # with the scheme this process sees, which is http behind a proxy
            # that terminates TLS. '*' would let any site open a socket.
            cors_allowed_origins=_socket_origin_allowed,
            cors_credentials=False,
            async_mode=async_mode,
            ping_timeout=120,
            ping_interval=45,
            max_http_buffer_size=10_000_000,
            engineio_logger=False,
            logger=False,
            # With True a client is connected before the connect handler can
            # refuse it, and could send events in between.
            always_connect=False,
            manage_session=False,
            transports=['websocket', 'polling'],
        )

    def _refresh_tracked_wallet_addresses(self):
        """Tell the block monitor which wallet addresses to follow."""
        try:
            self.block_monitor.set_tracked_wallet_addresses(
                self.image_renderer.wallet_api.get_watched_addresses())
        except Exception as e:
            print(f"⚠️ Could not refresh tracked wallet addresses: {e}")

    def _on_wallet_activity(self, _confirmed):
        """A tracked address was paid or spent from - refresh and redraw.

        Arrives the moment the transaction reaches the server. An unconfirmed
        payment counts as well, since the balance includes the mempool.
        """
        self._refresh_wallet_balances_and_redraw("Wallet activity")

    def _refresh_wallet_balances_and_redraw(self, what):
        """Re-read the watched balances, publish them, and redraw the panel."""
        try:
            wallet_api = self.image_renderer.wallet_api
            wallet_api.fetch_wallet_balances(current_block=self.current_block_height, force=True)
            cached = wallet_api.get_cached_wallet_balances()
            if cached:
                self._tell_signed_in('wallet_balance_updated', cached)
            # With the meme it already has, since the block has not changed.
            if self.image_is_current and self.current_block_height and self.current_block_hash:
                self._regenerate_image_with_cached_meme()
        except Exception as e:
            print(f"⚠️ {what} refresh failed: {e}")
        finally:
            # The page marks rows as scanning until progress events unmark them,
            # which a scan that raises or finds nothing never sends.
            self._tell_signed_in('wallet_scan_finished', {})

    def start_wallet_rescan(self):
        """
        Re-scan every watched balance from scratch, off the request thread.

        Answers whether a scan was started, not what it found: against an
        instance that is not the user's own a full scan is paced over minutes.
        The figures reach the settings page over the progress events.
        """
        wallet_api = self.image_renderer.wallet_api
        if wallet_api.scan_in_progress():
            return False  # the fetch lock would refuse a second one
        wallet_api.force_rescan()
        threading.Thread(
            target=self._refresh_wallet_balances_and_redraw,
            args=("Forced wallet re-scan",),
            daemon=True,
            name='wallet-rescan'
        ).start()
        return True

    def _init_wallet_scan_progress(self):
        """Forward wallet scan progress to the settings page over SocketIO.

        A first scan of a new key can run for minutes, and until it ends the
        figure in the table is only what has been counted so far.

        Registered on the module rather than on a WalletBalanceAPI, because the
        ImageRenderer that owns it is rebuilt on configuration changes.
        """
        def relay(event):
            if event.get('done'):
                # A finished scan settles which addresses are worth following.
                self._refresh_tracked_wallet_addresses()
            self._tell_signed_in('wallet_scan_progress', event)

        add_scan_progress_listener(relay)

    def _init_app_components(self):
        """Initialize the main application components."""
        self._init_flask_app()
        self._init_socketio()
        self._init_state()

        self.auth_manager = AuthManager(self.config_manager)
        self.translations = translations_for(self.config.get("language", "en"))
        self._init_api_clients()
        self.image_renderer = ImageRenderer(self.config, self.translations)
        self._init_block_monitor()
        self._init_wallet_scan_progress()

        # One per installation, generated on the first start.
        if not self.config_manager.get('donation_webhook_token'):
            self.config_manager.set('donation_webhook_token', secrets.token_hex(32))
            self.config_manager.save_config()
            print("✅ Generated donation webhook token")

        # Sets self.e_ink_enabled from the operator's switch and any error state
        # the previous run left behind.
        self._display_switch = self.config.get("e-ink-display-connected", True)
        self._load_display_state()
        print(f"⚙️ e-Paper display: {self._display_state()}")

        self._open_tang_store()
        self._load_donations()
        self._load_cache_metadata()
        self._setup_routes()
        self._setup_instant_startup()

        # Last, when everything a callback uses exists.
        self.config_manager.add_change_callback(self._on_config_file_changed)
        if os.name == 'nt':
            self.config_manager._reload_config_from_file()
            self.config_manager._notify_change_callbacks(self.config_manager.config)
        print("✅ mempaper application initialized successfully")

    def _init_state(self):
        """The state the mixins share, as it is before anything has been loaded."""
        self.block_notification_subscribers = set()  # socket ids
        self.mempool_api = None
        self.block_monitor = None

        # The images on disk, for a restart and for the display worker.
        self.current_image_path = "cache/current.png"
        self.current_webp_image_path = "cache/current.webp"
        self.current_eink_image_path = "cache/current_eink.png"
        self.cache_metadata_path = "cache/cache.json"
        self._disk_save_pending = False
        self._last_disk_save_time = 0

        # What the current image shows.
        self._cached_web_image_base64 = None  # data URI, ready to send
        self.current_block_height = None
        self.current_block_hash = None
        self.current_meme_path = None
        self.image_is_current = False
        self.displayed_info_blocks = []
        self.displayed_bitaxe_data = None

        # What the next one will show.
        self._precache = empty_precache()
        self._prerendered = empty_prerender()
        self._prerender_choice = None
        self.generation_lock = threading.Lock()
        self._block_processing_lock = threading.Lock()

        # The panel. The worker process is kept alive, as starting Python and
        # the driver takes about 10 s on a Pi Zero.
        self._display_worker = None
        self._display_worker_lock = threading.Lock()  # one refresh at a time
        self._display_worker_results = queue.Queue()
        self._last_display_error = None
        self._consecutive_display_failures = 0
        self._pending_eink_refresh = False  # one was asked for while the panel was busy
        self.last_eink_block_height = None
        self.last_eink_block_hash = None
        # Set on a new boot or after install.sh: the panel is then refreshed
        # once even with a current image, to confirm that the device is up.
        self._pending_boot_refresh = False

        self._donations_file = os.path.join("cache", "donations.json")
        self._latest_donation = None   # {amount_sats, message, timestamp}
        self._highest_donation = None
        self._donation_history = []    # newest first
        self._latest_donation_block_height = None  # for the "auto" display mode

        self._last_emitted_bitaxe = {}  # {ip: {'best_diff': ..., 'online': ...}}
        self._last_emitted_blocks = {}  # {address: count}
        self._dependency_health_issues = None  # list of {name, detail}

    def _init_block_monitor(self):
        """Create the block monitor. It starts with the background startup."""
        monitor = self.block_monitor = initialize_block_monitor(
            self.config_manager,
            self.on_new_block_received,
            self.on_new_block_notification
        )
        # A block found while the socket was down would otherwise wait for the
        # pre-cache loop to notice.
        monitor.on_reconnect = self._catch_up_after_reconnect
        monitor.on_reward_found = lambda: self._emit_found_blocks(self.config)
        # Only takes effect on an instance the user has confirmed is their own.
        monitor.on_wallet_activity = self._on_wallet_activity
        self._refresh_tracked_wallet_addresses()

    def _init_api_clients(self):
        """(Re)create the mempool client from the current config."""
        tor_recovery.set_auto_restart(self.config.get("tor_auto_restart", True))
        first = self.mempool_api is None
        self.mempool_api = MempoolAPI.from_config(self.config)
        if not first:
            return
        print(f"🌐 Mempool API: {self.mempool_api.base_url}")
        if self.mempool_api.proxies:
            print(f"🧅 Mempool traffic routed via Tor "
                  f"({self.config.get('tor_socks_host', '127.0.0.1')}:"
                  f"{self.config.get('tor_socks_port', 9050)})")

    def _catch_up_after_reconnect(self):
        """Ask the chain what it is at, now that the block socket is back."""
        try:
            tip = self.mempool_api.get_tip_height()
        except Exception as e:
            print(f"⚠️ Reconnect catch-up skipped: {e}")
            return
        if tip:
            self._check_for_missed_block(tip)

    def _background_image_generation(self, force_eink=False, use_cached_block=False, force_new_meme=False):
        """Bring the image up to date, unless another thread is at it.

        Args:
            force_eink: Refresh the panel even if it shows this block already.
            use_cached_block: Draw the known block instead of asking for the
                              chain tip, which takes about 5 s. For events that
                              are not about a block, such as a donation.
            force_new_meme: Pick another meme even for the same block.
        """
        if not self.generation_lock.acquire(blocking=False):
            print("⚙️ Image generation already in progress, skipping")
            return
        try:
            print("⚙️ Starting background image generation...")
            height, block_hash = self.current_block_height, self.current_block_hash
            if not (use_cached_block and height and block_hash):
                tip = self.mempool_api.get_current_block_info()
                height, block_hash = tip['block_height'], tip['block_hash']

            new_block = self.current_block_height != height
            if not new_block and self.current_block_hash == block_hash and self.image_is_current:
                return
            self._generate_new_image(height, block_hash, use_new_meme=force_new_meme or new_block,
                                     force_eink=force_eink)
            self._emit_new_image()
        except Exception as e:
            print(f"❌ Background image generation failed: {e}")
        finally:
            self.generation_lock.release()

    def _regenerate_image_with_cached_meme(self):
        """Redraw the current block with the meme it already has."""
        try:
            with self.generation_lock:
                print(f"⚙️ Regenerating images with cached meme for block {self.current_block_height}")
                if not os.path.exists(self.current_meme_path):
                    print(f"⚠️ Cached meme {self.current_meme_path} no longer exists, will select new one")
                    self.current_meme_path = None
                    self._generate_new_image(self.current_block_height, self.current_block_hash, use_new_meme=False)
                    return

                web_img, eink_img, _ = self._render_cached_meme(
                    self.current_block_height, self.current_block_hash, self._get_precached_data())
                self._publish_web_image(web_img)
                if eink_img is not None:
                    self._write_eink_image(eink_img)
                self.image_is_current = True
                self._deferred_save_cache_metadata()
                if self.e_ink_enabled:
                    self._push_eink_image()
                self._emit_new_image()
                self._start_wallet_refresh(self.current_block_height)
                threading.Thread(target=self._prerender_next_block, daemon=True).start()
        except Exception as e:
            print(f"❌ Error regenerating image with cached meme: {e}")
            self._generate_new_image(self.current_block_height, self.current_block_hash, use_new_meme=False)

    def _start_wallet_refresh(self, block_height):
        """Re-read the watched balances in the background, if they are shown."""
        if not self.config.get("show_wallet_balances_block", True):
            return
        if self.image_renderer.wallet_api.scan_in_progress():
            return
        threading.Thread(target=self._refresh_wallet_balances,
                         args=(block_height,), daemon=True).start()

    def _refresh_wallet_balances(self, block_height):
        """Scan the watched balances for one block.

        Uses the renderer's own client, which remembers which block it scanned
        last and holds the lock that keeps two scans from running at once. The
        client persists a good result itself and returns an error dict for
        anything else, so there is nothing to store here.
        """
        try:
            wallet_api = self.image_renderer.wallet_api
            before = (wallet_api.get_cached_wallet_balances() or {}).get("total_btc") or 0
            fresh = wallet_api.fetch_wallet_balances(current_block=block_height)
            if not isinstance(fresh, dict) or fresh.get('error'):
                return
            after = fresh.get("total_btc") or 0
            if after != before:
                print(f"⚙️ Wallet balance changed: {before:.8f} → {after:.8f} BTC")
        except Exception as e:
            print(f"❌ Wallet refresh failed: {e}")
            traceback.print_exc()

    def _render_cached_meme(self, block_height, block_hash, readings):
        """Draw this block with the meme already on show: (web, e-ink, meme path)."""
        self.image_renderer._donation_data = self._get_active_donation()
        return self.image_renderer.render_dual_images_with_cached_meme(
            block_height, block_hash, self.current_meme_path, mempool_api=self.mempool_api, **readings)

    def _render_new_meme(self, block_height, block_hash, readings):
        """Draw this block with a newly picked meme: (web, e-ink, meme path)."""
        self.image_renderer._donation_data = self._get_active_donation()
        web_img, eink_img, meme_path, blocks = self.image_renderer.render_dual_images(
            block_height, block_hash, mempool_api=self.mempool_api, **readings)
        self.displayed_info_blocks = blocks
        if 'bitaxe' in blocks and readings['precached_bitaxe']:
            self.displayed_bitaxe_data = readings['precached_bitaxe']
        return web_img, eink_img, meme_path

    def _generate_new_image(self, block_height, block_hash, use_new_meme=True, force_eink=False):
        """Draw this block and make it the current image. Returns whether that worked."""
        print(f"⚙️ Generating dashboard image for block {block_height}...")
        readings = self._get_precached_data()
        if use_new_meme or not self.current_meme_path or not os.path.exists(self.current_meme_path):
            print("⚙️ Selecting new random meme for this block...")
            render = self._render_new_meme
        else:
            print(f"🎭 Using cached meme for consistency: {os.path.basename(self.current_meme_path)}")
            render = self._render_cached_meme
        web_img, eink_img, self.current_meme_path = render(block_height, block_hash, readings)

        # A newer block may have been shown while this one was being drawn.
        if self._is_outdated(block_height):
            print(f"⏭️ Skipping image save for old block {block_height} (current: {self.current_block_height})")
            return False

        try:
            self._publish_web_image(web_img)
            if eink_img is not None:
                self._write_eink_image(eink_img)
            print(f"💾 Images cached for block {block_height}")
        except Exception as e:
            print(f"❌ Failed to save images: {e}")
            traceback.print_exc()
            return False

        self.current_block_height = block_height
        self.current_block_hash = block_hash
        self.image_is_current = True
        self._deferred_save_cache_metadata()

        self._update_panel(block_height, force_eink)
        self._start_wallet_refresh(block_height)
        threading.Thread(target=self._prerender_next_block, daemon=True).start()
        return True

    def _is_outdated(self, block_height):
        """Whether a newer block than this one is on show."""
        return block_height < (self.current_block_height or 0)

    def _update_panel(self, block_height, force):
        """Show the new e-ink image, unless the panel has this block already."""
        if self._onboarding_connected_active:
            # The image generated when that screen's 60 s are over replaces it.
            print('⏭️ Skipping e-ink update — onboarding connected screen is active')
            return
        if not (self.e_ink_enabled or self._retry_display_in_error()):
            return
        if force or self._display_fault or int(block_height or 0) != int(self.last_eink_block_height or 0):
            self._push_eink_image()

    def on_new_block_received(self, block_height, block_hash):
        """Show a block the websocket has announced."""
        try:
            height = int(block_height)
        except (ValueError, TypeError) as e:
            print(f"❌ Failed to convert block height {block_height}: {e}")
            return
        if not self._is_newer_block(height) or not self._block_processing_lock.acquire(blocking=False):
            return
        try:
            # Another thread may have processed it before the lock was free.
            if not self._is_newer_block(height):
                return
            self.image_is_current = False
            try:
                if self._use_prerendered_image(height, block_hash):
                    return
            except Exception as e:
                print(f"⚠️ Pre-rendered image failed, falling back to fresh generation: {e}")
            self.regenerate_dashboard(height, block_hash)
        finally:
            self._block_processing_lock.release()

    def _is_newer_block(self, height):
        try:
            return height > int(self.current_block_height)
        except (ValueError, TypeError):
            return True  # none shown yet

    def regenerate_dashboard(self, block_height, block_hash):
        """Draw a block, send it to the dashboards and show it on the panel."""
        if not self.generation_lock.acquire(blocking=False):
            return
        try:
            if (self.current_block_height == block_height and
                    self.current_block_hash == block_hash and
                    self.image_is_current and
                    os.path.exists(self.current_image_path) and
                    os.path.exists(self.current_eink_image_path)):
                print(f"💾 Dashboard already current for block {block_height} - no regeneration needed")
                return
            for attempt in range(1, _RENDER_ATTEMPTS + 1):
                if attempt > 1:
                    print("🔁 Retrying image generation in 2 seconds...")
                    time.sleep(2)
                if self._draw_and_send(block_height, block_hash, attempt) or self._is_outdated(block_height):
                    return
            print(f"❌ All {_RENDER_ATTEMPTS} attempts to generate dashboard image failed for block {block_height}")
        finally:
            self.generation_lock.release()

    def _draw_and_send(self, block_height, block_hash, attempt):
        try:
            if self._generate_new_image(block_height, block_hash):
                self._emit_new_image()
                return True
            print(f"❌ No image was generated (attempt {attempt})")
        except Exception as e:
            print(f"❌ Error regenerating dashboard for block {block_height} (attempt {attempt}): {e}")
            traceback.print_exc()
        return False

    def _setup_routes(self):
        """Register every route. Groups live in the routes package."""
        from routes import (setup, static_assets, pages, auth, config_api, media,
                            nostr, wallet, bitaxe, system, packages, updates,
                            display, wheels, sockets)

        for _group in (setup, static_assets, pages, auth, config_api, media,
                       nostr, wallet, bitaxe, system, packages, updates,
                       display, wheels, sockets):
            _group.register(self)

    def _flush_pending_caches_on_shutdown(self):
        """Write the state whose saving is still being debounced.

        A `systemctl restart` sends SIGTERM and leaves no time for the
        background threads, so a balance updated just before would be lost.
        """
        print("🛑 Shutdown signal received — flushing pending cache writes...")
        try:
            get_unified_cache().flush()
        except Exception as e:
            print(f"⚠️ Failed to flush unified cache on shutdown: {e}")
        try:
            if self._disk_save_pending:
                self._write_cache_metadata_to_disk()
        except Exception as e:
            print(f"⚠️ Failed to flush cache metadata on shutdown: {e}")

    def _install_shutdown_flush_handler(self):
        """Flush pending cache writes before the process exits on SIGTERM.

        Gunicorn has a handler of its own by now, which lets open requests
        finish. It still runs, and the flush goes on beside it: a handler can
        interrupt gevent's event loop, where waiting for a lock is an error.
        """
        server_handler = signal.getsignal(signal.SIGTERM)

        def _handler(signum, frame):
            if callable(server_handler):
                _thread.start_new_thread(self._flush_pending_caches_on_shutdown, ())
                server_handler(signum, frame)
            else:
                self._flush_pending_caches_on_shutdown()
                os._exit(0)
        try:
            signal.signal(signal.SIGTERM, _handler)
        except Exception as e:
            print(f"⚠️ Could not install shutdown flush handler: {e}")

    def run(self, host='0.0.0.0', port=5000, debug=False):
        """Serve the app without gunicorn."""
        print(f"🚀 Starting mempaper server on {host}:{port}")

        if self.socketio:
            self.socketio.run(self.app, host=host, port=port, debug=debug, allow_unsafe_werkzeug=True)
        else:
            print("⚙️ Running Flask app without SocketIO")
            self.app.run(host=host, port=port, debug=debug)


_app_instance = None


def get_app_instance():
    """The one MempaperApp of this process, created on first use."""
    global _app_instance
    if _app_instance is None:
        _app_instance = MempaperApp()
        _app_instance._install_shutdown_flush_handler()
        # Start background tasks (runs under both gunicorn and direct mode)
        _app_instance._start_pillow_rebuild_if_needed()
        _app_instance._start_wheel_rebuild_if_needed(start=False)
        _app_instance._start_auto_update_scheduler()
    return _app_instance


def create_app():
    """The Flask application, for WSGI servers."""
    return get_app_instance().app


def get_socketio():
    """The Socket.IO server, for WSGI servers."""
    return get_app_instance().socketio


if __name__ == '__main__':
    print("🚀 Starting mempaper Bitcoin Dashboard (Direct Mode)")
    print("=" * 60)
    mempaper_app = get_app_instance()
    mempaper_app.run(debug=False)
