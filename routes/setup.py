"""Onboarding: nmcli wrappers, Wi-Fi scanning, the background credential-apply
worker, captive-portal detection and the /api/setup/* surface.
"""

from flask import jsonify
from flask import redirect
from flask import render_template
from flask import request
from flask import url_for
from lib.image_renderer import ImageRenderer
from utils.translations import translations
from utils.errors import safe_error
from utils.route_group import RouteGroup
import json
import os
import threading
import time

routes = RouteGroup()
register = routes.register


def setup_mode_enabled(self):
    return self._is_setup_mode_enabled()


def setup_mode_payload(self):
    return self._setup_mode_payload()


# Tracks async Wi-Fi connect state so JS can poll after response is sent.
_wifi_connect_state = {'status': 'idle', 'message': '', 'connection': ''}


def _note_connect_state(status, message, **more):
    _wifi_connect_state.update(status=status, message=message, **more)


def apply_wifi_credentials_background(self, interface, ssid, password, hidden):
    """Runs in a background thread AFTER the HTTP response has been sent."""
    # _manual_wifi_connect_in_progress is set by the route handler before
    # this thread is even started (see setup_wifi_connect() below) — not
    # here — so the recovery monitor can never observe it as still False
    # while a connect attempt is already underway.
    try:
        _note_connect_state('connecting', f'Connecting to {ssid}...')
        # Short delay so the HTTP response definitely leaves the socket first.
        time.sleep(1)
        error = _connect_to_wifi(self, interface, ssid, password, hidden)
        if error:
            print(f'❌ Wi-Fi setup failed: {error}')
            _note_connect_state('failed', error)
            # Restore hotspot so user can try again.
            self._bring_up_setup_hotspot(interface)
    finally:
        self._manual_wifi_connect_in_progress = False


def _connect_to_wifi(self, interface, ssid, password, hidden):
    """Leave the hotspot and join a network. Returns what went wrong, if anything."""
    # A delivery-reset boot can bring the hotspot up before NetworkManager
    # itself has finished starting — wait for it here rather than let the
    # nmcli calls below fail against a not-yet-ready NM.
    if self._wait_for_nm_ready() is None:
        return 'Device is still starting up — please try again in a minute.'

    _leave_hotspot(self, interface, ssid)
    error = _join_network(self, interface, ssid, password, hidden)
    if error:
        return error

    # Give NetworkManager a moment to fully establish the connection
    # (DHCP lease, DNS, etc.), then poll: it may still be negotiating.
    print('⏳ Waiting for DHCP/DNS to settle...')
    time.sleep(8)
    status = {}
    for _ in range(6):
        status = self._current_wifi_status(interface)
        if status.get('connected'):
            break
        time.sleep(3)
    if not status.get('connected'):
        # The profile IS saved — try activating it by name as a last resort.
        print('⚠️ nmcli succeeded but device not connected yet — trying connection up by name...')
        self._nmcli(['connection', 'up', ssid, 'ifname', interface], timeout=30)
        time.sleep(10)
        status = self._current_wifi_status(interface)
    if not status.get('connected'):
        return 'Connection attempt did not complete — check credentials'

    _finish_setup(self, status.get('connection', ssid))
    return None


def _leave_hotspot(self, interface, ssid):
    """Take down the setup hotspot and ready the radio for client mode.

    Stops hostapd/dnsmasq, removes the iptables redirects, and deletes all stale
    mempaper-setup profiles. The setup-mode flag stays: a failed attempt brings
    the hotspot back.
    """
    print(f'📶 Tearing down setup hotspot to connect to {ssid}...')
    self._remove_wlan0_unmanaged_override()
    self._release_hotspot_for_probe(interface)
    self._cleanup_legacy_setup_hotspots()

    # The radio needs time to transition from AP back to managed/station
    # mode.  On RPi Zero W this can take several seconds.
    print('⏳ Waiting for radio to transition from AP to client mode...')
    time.sleep(5)
    _rescan(self, interface)


def _rescan(self, interface):
    """Have NM discover nearby networks; it has no results after AP mode."""
    self._nmcli(['device', 'wifi', 'rescan', 'ifname', interface])
    time.sleep(3)


def _output_of(result):
    """What a failed nmcli command had to say."""
    return ((result.stderr or '').strip() or (result.stdout or '').strip()) if result is not None else ''


def _join_network(self, interface, ssid, password, hidden):
    """Connect to a network. Returns what went wrong, if anything."""
    command = ['device', 'wifi', 'connect', ssid, 'ifname', interface]
    if password:
        command += ['password', password]
    if hidden:
        command += ['hidden', 'yes']

    # Up to 3 times — the first attempt often fails because the radio hasn't
    # fully settled after AP teardown.
    attempts = 3
    for attempt in range(1, attempts + 1):
        print(f'📡 WiFi connect attempt {attempt}/{attempts} to {ssid}...')
        result = self._nmcli(command, timeout=45)
        if result is not None and result.returncode == 0:
            print(f'✅ nmcli connect command succeeded on attempt {attempt}')
            return None
        error = _output_of(result)
        print(f'⚠️ WiFi connect attempt {attempt} failed: {error}')
        # nmcli could not tell the security type from its scan results;
        # repeating the same command fails the same way.
        if 'key-mgmt' in error or attempt == attempts:
            break
        time.sleep(5)
        _rescan(self, interface)

    # 'device wifi connect' depends on NM's scan results to choose the
    # security settings. A profile of our own needs no scan.
    print(f'📡 Joining {ssid} with an explicit profile instead...')
    fallback = self._connect_wifi_with_profile(interface, ssid, password, hidden)
    if fallback is not None and fallback.returncode == 0:
        print('✅ Explicit profile activated')
        return None
    print(f'⚠️ Explicit profile failed too: {_output_of(fallback)}')
    return error or 'Failed to connect to Wi-Fi network'


def _finish_setup(self, connection):
    """Leave setup mode, now that the device is on a network."""
    try:
        os.remove(self.setup_mode_flag_path)
    except OSError:
        pass
    from utils import network_gate
    network_gate.set_offline(False)
    _note_connect_state('connected', f'Connected to {connection}', connection=connection)
    print(f'✅ Setup Wi-Fi connected to {connection}')
    # Clean up all leftover mempaper-setup profiles
    self._cleanup_legacy_setup_hotspots()
    self._nmcli(['connection', 'delete', 'mempaper-setup'])
    if self.e_ink_enabled:
        threading.Thread(target=self._display_onboarding_connected_screen, daemon=True).start()


@routes.route('/setup')
def setup_wifi_page(self):
    """Public Wi-Fi onboarding page (only available in setup mode)."""
    if not setup_mode_enabled(self):
        return redirect(url_for('dashboard'))

    setup_data = setup_mode_payload(self)

    # No page password. There used to be one, derived from the interface
    # MAC - which the AP broadcasts as its BSSID, so every client in range
    # could compute it - and it guarded a page reached over an open
    # network, where the Wi-Fi and admin credentials being typed into it
    # travelled in the clear anyway. The hotspot is WPA2 now, with a random
    # passphrase shown only on the panel: joining the network is the
    # authentication, and it protects the packets as well as the page.

    # Collect setup_* keys from all languages for client-side i18n
    setup_i18n = {}
    for lang_code, lang_dict in translations.items():
        setup_i18n[lang_code] = {k: v for k, v in lang_dict.items()
                                 if k.startswith('setup_') or k == 'onboarding_select_language'}
    return render_template(
        'setup_wifi.html',
        ssid=setup_data.get('ssid', ''),
        dark_mode=self.config.get('color_mode_dark', False),
        setup_i18n_json=json.dumps(setup_i18n, ensure_ascii=False),
    )

# Captive-portal detection endpoints used by Android / iOS / Windows.
# ── Captive-portal detection ──────────────────────────────
# When in setup/hotspot mode, ALL captive-portal probe URLs return
# a 302 redirect to the setup page.  This is what triggers the
# "Sign in to WiFi network" popup on Android, iOS, and Windows.
#
# Combined with the wildcard dnsmasq (all DNS → hotspot IP) and
# iptables port redirect (80/443 → Flask), this mirrors the proven
# approach used by Bitaxe AxeOS / ESP-IDF captive portals.
#
# Previous approach returned 204/success for Android probes to
# "keep the connection stable" — but this backfired because Android
# then expected real internet and disconnected when it failed.


def _absolute_setup_url(self):
    """Build an absolute http://<hotspot-ip>:<port>/setup URL.

    Redirecting with a bare '/setup' (Flask's default relative
    url_for()) leaves the browser on whatever external host it was
    probing (e.g. www.msftconnecttest.com) — the page still loads
    (DNS/iptables route it to us either way), but every relative
    /static/... asset request then also carries that external host,
    gets caught by captive_portal_catch_all() below, and is bounced
    back to /setup instead of actually being served — the page
    renders with no CSS/JS. An absolute URL corrects the browser's
    host immediately so assets load normally afterward.
    """
    interface = self._detect_wifi_interface()
    hotspot_ip = self._get_hotspot_ip(interface)
    port = self._get_web_port()
    return f'http://{hotspot_ip}:{port}/setup'


@routes.route('/generate_204')
@routes.route('/hotspot-detect.html')
@routes.route('/ncsi.txt')
@routes.route('/connecttest.txt')
@routes.route('/library/test/success.html')  # iOS
@routes.route('/success.txt')                # macOS Sonoma
@routes.route('/canonical.html')             # Windows 11
def captive_portal_redirect(self):
    # No-store: prevents a client that cached this response on a
    # previous captive network from skipping the probe on ours.
    if setup_mode_enabled(self):
        resp = redirect(_absolute_setup_url(self), code=302)
    else:
        resp = self.app.response_class(status=204)
    resp.headers['Cache-Control'] = 'no-store, must-revalidate'
    return resp


@routes.before_request
def captive_portal_catch_all(self):
    """Redirect any request to an unknown host while in setup mode."""
    if not setup_mode_enabled(self):
        return None
    host = request.host.split(':')[0]
    # Pass through requests already destined for the Pi
    local_hosts = {'192.168.12.1', '10.42.0.1', 'localhost', '127.0.0.1'}
    if host in local_hosts:
        return None
    # Let /setup, /api/setup, and /static through even when the Host
    # header is still an external domain (e.g. connectivitycheck.gstatic.com):
    # /setup and /api/setup because captive-portal browsers can still
    # follow our 302 while keeping the external host (blocking them
    # here would create a redirect loop), and /static so CSS/JS/icons
    # referenced by relative URLs actually load instead of being
    # bounced back to /setup on every asset request.
    if request.path == '/setup' or request.path.startswith('/setup/') \
            or request.path.startswith('/api/setup') \
            or request.path.startswith('/static/'):
        return None
    # Everything else (captive-portal probes via external domains) →
    # redirect to setup page. No-store for the same reason as
    # captive_portal_redirect() above.
    resp = redirect(_absolute_setup_url(self), code=302)
    resp.headers['Cache-Control'] = 'no-store, must-revalidate'
    return resp


@routes.route('/api/setup/wifi/scan', methods=['GET'])
def setup_wifi_scan(self):
    if not setup_mode_enabled(self):
        return jsonify({'success': False, 'message': 'Setup mode is not active'}), 403

    interface = self._detect_wifi_interface()
    networks = self._scan_wifi(interface) or []
    status = self._current_wifi_status(interface)

    return jsonify({
        'success': True,
        'interface': interface,
        'networks': networks,
        'status': status,
    })


@routes.route('/api/setup/wifi/connect', methods=['POST'])
def setup_wifi_connect(self):
    if not setup_mode_enabled(self):
        return jsonify({'success': False, 'message': 'Setup mode is not active'}), 403

    data = request.json or {}
    ssid = (data.get('ssid') or '').strip()
    password = data.get('password', '')
    hidden = bool(data.get('hidden', False))
    language = (data.get('language') or '').strip()

    if not ssid:
        return jsonify({'success': False, 'message': 'SSID is required'}), 400
    if password and len(password) < 8:
        return jsonify({'success': False, 'message': 'Wi-Fi password must be at least 8 characters'}), 400

    # Persist selected language to config so the whole app uses it.
    if language and language in ('en', 'de', 'es', 'fr', 'it'):
        self.config_manager.set('language', language)
        self.config_manager.save_config()
        self.config['language'] = language
        self.translations = translations.get(language, translations['en'])
        # Recreate image renderer so dashboard images use the new language
        self.image_renderer = ImageRenderer(self.config, self.translations)

    interface = self._detect_wifi_interface()

    # Reset state and fire background thread BEFORE touching the radio.
    # This ensures the HTTP response is sent while hotspot is still up.
    _wifi_connect_state['status'] = 'connecting'
    _wifi_connect_state['message'] = f'Connecting to {ssid}...'
    _wifi_connect_state['connection'] = ''
    # Set here, synchronously, rather than as the background thread's
    # first line: otherwise the recovery monitor can see
    # _wifi_connect_pending below before the not-yet-started thread
    # sets this flag, and run its own _release_hotspot_for_probe()
    # concurrently with the one about to start — both threads tearing
    # down/rebuilding the hotspot and connecting at once, corrupting
    # NM's scan cache ("No network with SSID '<ssid>' found").
    self._manual_wifi_connect_in_progress = True
    self._wifi_connect_pending = True  # signal recovery monitor to probe immediately on failure
    threading.Thread(
        target=apply_wifi_credentials_background,
        args=(self, interface, ssid, password, hidden),
        daemon=True,
    ).start()

    return jsonify({
        'success': True,
        'connecting': True,
        'message': f'Connecting to {ssid}... please wait',
    })


@routes.route('/api/setup/wifi/connect_status', methods=['GET'])
def setup_wifi_connect_status(self):
    """Poll this after posting to /connect to find out the result."""
    return jsonify({
        'success': True,
        'status': _wifi_connect_state['status'],
        'message': _wifi_connect_state['message'],
        'connection': _wifi_connect_state['connection'],
    })


@routes.route('/api/setup/status', methods=['GET'])
def setup_wifi_status(self):
    interface = self._detect_wifi_interface()
    return jsonify({
        'success': True,
        'setup_mode': setup_mode_enabled(self),
        'interface': interface,
        'wifi': self._current_wifi_status(interface),
    })


@routes.route('/api/setup/admin_needed', methods=['GET'])
def setup_admin_needed(self):
    """Return whether first-time admin creation is still required.
    Safe to call at any time — never exposes credentials."""
    needed = not self.auth_manager.password_manager.is_password_set()
    return jsonify({'success': True, 'admin_needed': needed})


@routes.route('/api/setup/create_admin', methods=['POST'])
def setup_create_admin(self):
    """Create the first admin user.  Only allowed when no user exists yet,
    so this endpoint cannot be used to hijack an already-configured device."""
    if not setup_mode_enabled(self):
        return jsonify({'success': False, 'message': 'Setup mode is not active'}), 403

    # Hard guard: refuse if any user already exists.
    if self.auth_manager.password_manager.is_password_set():
        return jsonify({
            'success': False,
            'message': 'Admin user already configured — use the settings page to manage users.',
        }), 403

    data = request.json or {}
    username = (data.get('username') or '').strip()
    password = data.get('password', '')
    confirm  = data.get('confirm_password', '')

    if not username:
        return jsonify({'success': False, 'message': 'Username is required'}), 400
    if len(username) < 3:
        return jsonify({'success': False, 'message': 'Username must be at least 3 characters'}), 400
    if len(password) < 8:
        return jsonify({'success': False, 'message': 'Password must be at least 8 characters'}), 400
    if password != confirm:
        return jsonify({'success': False, 'message': 'Passwords do not match'}), 400

    ok = self.auth_manager.password_manager.create_user(username, password)
    if not ok:
        return jsonify({'success': False, 'message': 'Failed to save user — check logs'}), 500

    print(f"✅ Setup: first admin user '{username}' created via onboarding portal")
    return jsonify({'success': True, 'message': f"User '{username}' created successfully"})


@routes.route('/api/setup/reset_device', methods=['POST'])
def setup_reset_device(self):
    """Reset admin credentials and sensitive user data.

    Only allowed while the device is in setup/hotspot mode so that a
    user who forgot their admin password can recover without SSH access.
    """
    if not setup_mode_enabled(self):
        return jsonify({'success': False, 'message': 'Setup mode is not active'}), 403

    try:
        self._perform_user_data_reset()
        print("✅ Setup: device reset via onboarding portal")
        return jsonify({'success': True, 'message': 'Device reset successful'})
    except Exception as e:
        print(f"❌ Setup reset failed: {e}")
        return jsonify({'success': False, 'message': safe_error(e)}), 500
