"""Health, saved Wi-Fi management, power control and SSH key management.
"""

from flask import jsonify
from flask import request
from services.wifi import WIFI_TYPES, nmcli_properties, nmcli_rows
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
from utils.service_control import restart_now
import os
import subprocess
import threading
import time

routes = RouteGroup()
register = routes.register


# ── Software Update Endpoints ────────────────────────────────


def _update_in_progress(self):
    return bool(getattr(self, '_update_running', False)
                or getattr(self, '_apt_running', False))


def _refuse_during_update(self):
    """A 409 response while an update is installing, else None.

    Restarting, rebooting or powering off part-way through an install can
    leave the code, the packages or the filesystem half-written. The
    settings page disables these buttons, but only in the tab that started
    the update; this is the check that holds for every other client.
    """
    if not _update_in_progress(self):
        return None
    msg = self.translations.get(
        'update_running_tooltip',
        'Update running - please wait until it finishes')
    return jsonify({'success': False, 'error': msg}), 409


@routes.route('/api/health', methods=['GET'])
def health_check(self):
    """Health check endpoint for update polling."""
    return jsonify({
        'status': 'ok',
        'started': self._startup_timestamp,
        'boot_id': getattr(self, '_current_boot_id', None),
        # Lets a page opened (or reloaded) mid-update keep the device
        # controls disabled, as the tab that started the update does.
        'update_running': _update_in_progress(self),
    })


# ── WiFi Management API ───────────────────────────────────────────
@routes.route('/api/wifi/saved', methods=['GET'])
@signed_in
def wifi_saved_list(self):
    """List saved WiFi connections with priority and active status."""
    try:
        # Use sudo to see system-owned connections
        result = self._nmcli(['-t', '-f', 'NAME,UUID,TYPE', 'connection', 'show'])
        if result is None or result.returncode != 0:
            return jsonify({'success': False, 'error': 'nmcli not available'}), 500

        status = self._current_wifi_status(self._detect_wifi_interface())
        connections = [_describe_profile(self, name, uuid, active=status['connected'] and name == status['connection'])
                       for name, uuid, kind in nmcli_rows(result, 3)
                       # Skip setup hotspot profiles
                       if kind in WIFI_TYPES and not self._is_setup_hotspot_connection(name)]

        # Sort by priority (highest first), then by name
        connections.sort(key=lambda c: (-c['priority'], c['name'].lower()))
        return jsonify({'success': True, 'connections': connections})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


def _describe_profile(self, name, uuid, active):
    """A saved connection as the settings page shows it."""
    details = nmcli_properties(self._nmcli_read(['connection', 'show', uuid]))
    try:
        priority = int(details.get('connection.autoconnect-priority', 0))
    except ValueError:
        priority = 0
    return {
        'name': name,
        'uuid': uuid,
        'ssid': details.get('802-11-wireless.ssid', name),
        'priority': priority,
        'autoconnect': details.get('connection.autoconnect', 'yes').lower() == 'yes',
        'active': active,
        'open': details.get('802-11-wireless-security.key-mgmt', '') in ('', '--'),
    }


def _nmcli_failure(result, default='nmcli failed'):
    """The 500 answer for an nmcli command that failed, or None if it worked."""
    if result is not None and result.returncode == 0:
        return None
    error = (result.stderr or result.stdout or '').strip() if result else default
    return jsonify({'success': False, 'error': error}), 500


@routes.route('/api/wifi/saved/<uuid>', methods=['DELETE'])
@signed_in
def wifi_delete_connection(self, uuid):
    """Delete a saved WiFi connection (cannot delete active connection)."""
    try:
        if self._current_wifi_status(self._detect_wifi_interface())['connected']:
            active = nmcli_rows(
                self._nmcli_read(['-t', '-f', 'NAME,UUID,TYPE', 'connection', 'show', '--active']), 2)
            if any(active_uuid == uuid for _, active_uuid in active):
                return jsonify({'success': False, 'error': 'Cannot delete the currently connected WiFi'}), 400

        # --wait, because nmcli's own default is 10 seconds and it reports
        # "Timeout expired (10 seconds)" when NetworkManager has not
        # confirmed by then. On a single-core device it routinely has not,
        # while the deletion itself goes through a moment later. The subprocess
        # budget stays above nmcli's, or Python would cut off the wait it
        # was just asked to make.
        failure = _nmcli_failure(self._nmcli(['--wait', '30', 'connection', 'delete', uuid], timeout=40))
        if failure:
            # nmcli giving up waiting is not the same as the deletion
            # failing. Ask what is actually on the device before reporting
            # a failure for something that already happened.
            check = self._nmcli_read(['-t', '-f', 'UUID', 'connection', 'show'])
            if check is None or check.returncode != 0 or [uuid] in nmcli_rows(check, 1):
                return failure
            print(f"ℹ️ nmcli reported an error but {uuid} is gone — deletion succeeded")
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/wifi/add', methods=['POST'])
@signed_in
def wifi_add_connection(self):
    """Add a new WiFi connection."""
    try:
        data = request.get_json()
        ssid = (data.get('ssid') or '').strip()
        password = (data.get('password') or '').strip()
        hidden = data.get('hidden', False)

        if not ssid:
            return jsonify({'success': False, 'error': 'SSID is required'}), 400
        if password and len(password) < 8:
            return jsonify({'success': False, 'error': 'Password must be at least 8 characters'}), 400

        iface = self._detect_wifi_interface()

        # Build nmcli command to add the connection (don't activate it)
        cmd = ['connection', 'add', 'type', 'wifi', 'ifname', iface,
               'con-name', ssid, 'ssid', ssid,
               'connection.autoconnect', 'yes']
        if hidden:
            cmd += ['802-11-wireless.hidden', 'yes']

        result = self._nmcli(cmd, timeout=15)
        failure = _nmcli_failure(result)
        if failure:
            return failure

        # Set password if provided (WPA-PSK)
        if password:
            self._nmcli(['connection', 'modify', ssid,
                         'wifi-sec.key-mgmt', 'wpa-psk',
                         'wifi-sec.psk', password])

        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/wifi/priority', methods=['POST'])
@signed_in
def wifi_set_priority(self):
    """Set preferred WiFi by adjusting autoconnect-priority."""
    try:
        data = request.get_json()
        uuid = (data.get('uuid') or '').strip()
        priority = data.get('priority', 100)

        if not uuid:
            return jsonify({'success': False, 'error': 'UUID is required'}), 400

        result = self._nmcli(['connection', 'modify', uuid,
                              'connection.autoconnect-priority', str(int(priority))])
        failure = _nmcli_failure(result)
        if failure:
            return failure

        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/wifi/scan', methods=['GET'])
@signed_in
def wifi_scan_networks(self):
    """Scan for nearby WiFi networks."""
    try:
        saved = self._saved_wifi_ssids()
        networks = self._scan_wifi(self._detect_wifi_interface(), saved)
        if networks is None:
            return jsonify({'success': False, 'error': 'Scan failed'}), 500
        for network in networks:
            network['saved'] = network['ssid'] in saved.values()
        return jsonify({'success': True, 'networks': networks})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/wifi/connect', methods=['POST'])
@signed_in
def wifi_connect(self):
    """Connect to a saved WiFi network by UUID."""
    try:
        data = request.get_json()
        uuid = (data.get('uuid') or '').strip()
        if not uuid:
            return jsonify({'success': False, 'error': 'UUID is required'}), 400

        result = self._nmcli(['connection', 'up', uuid], timeout=30)
        failure = _nmcli_failure(result, 'Connection failed')
        if failure:
            return failure

        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/wifi/modify', methods=['POST'])
@signed_in
def wifi_modify_connection(self):
    """Modify password of a saved WiFi connection."""
    try:
        data = request.get_json()
        uuid = (data.get('uuid') or '').strip()
        password = (data.get('password') or '').strip()

        if not uuid:
            return jsonify({'success': False, 'error': 'UUID is required'}), 400
        if password and len(password) < 8:
            return jsonify({'success': False, 'error': 'Password must be at least 8 characters'}), 400

        if password:
            result = self._nmcli(['connection', 'modify', uuid,
                                  'wifi-sec.key-mgmt', 'wpa-psk',
                                  'wifi-sec.psk', password])
            failure = _nmcli_failure(result, 'Modify failed')
            if failure:
                return failure

        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500

# ── Device Power Management API ────────────────────────────────────


def _wait_for_display_idle(self, action, timeout=None):
    """Block until no e-ink refresh is in flight, or the wait runs out.

    Cutting power part-way through a refresh leaves the waveform unfinished
    and DC bias sitting on the pixels, which is the one thing an e-ink panel
    must not be subjected to. A 13.3" panel takes over a minute on a Pi
    Zero, and these routes previously powered off two seconds after the
    click.

    Bounded rather than an unconditional wait: the vendor driver's busy-pin
    polling has no timeout of its own, so a panel that has stopped answering
    would otherwise make the device impossible to turn off from the web UI.
    The bound is the refresh budget itself - anything shorter gives up while
    a refresh that is still within its allowance holds the panel.
    """
    lock = getattr(self, '_display_worker_lock', None)
    if lock is None:
        return
    if timeout is None:
        timeout = getattr(self, 'DISPLAY_REFRESH_TIMEOUT_SECS', 240)
    if lock.acquire(timeout=timeout):
        lock.release()
        print(f"✅ Display idle — safe to {action}")
    else:
        print(f"⚠️ Display lock timeout after {timeout}s — {action} anyway; "
              f"the panel may be left mid-refresh")


@routes.route('/api/system/restart-service', methods=['POST'])
@signed_in
def restart_service(self):
    """Restart the mempaper service."""
    refused = _refuse_during_update(self)
    if refused:
        return refused
    try:
        def _do_restart():
            time.sleep(1)
            _wait_for_display_idle(self, 'restart')
            restart_now()
        threading.Thread(target=_do_restart, daemon=True).start()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/system/reboot', methods=['POST'])
@signed_in
def reboot_device(self):
    """Reboot the entire device."""
    refused = _refuse_during_update(self)
    if refused:
        return refused
    try:
        def _do_reboot():
            # Mark this as an authenticated, intentional reboot so
            # _check_power_cycle_reset() on the next boot doesn't count it
            # toward the panic-recovery threshold (see GRACEFUL_REBOOT_MARKER_PATH).
            try:
                os.makedirs('cache', exist_ok=True)
                with open(self.GRACEFUL_REBOOT_MARKER_PATH, 'w', encoding='utf-8') as f:
                    f.write('')
            except OSError as e:
                print(f'⚠️ Could not write graceful-reboot marker: {e}')
            time.sleep(2)
            _wait_for_display_idle(self, 'reboot')
            subprocess.run(
                ['sudo', 'systemctl', 'reboot'],
                timeout=30
            )
        threading.Thread(target=_do_reboot, daemon=True).start()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/system/shutdown', methods=['POST'])
@signed_in
def shutdown_device(self):
    """Shut down (power off) the device."""
    refused = _refuse_during_update(self)
    if refused:
        return refused
    try:
        def _do_shutdown():
            time.sleep(2)
            _wait_for_display_idle(self, 'power off')
            subprocess.run(
                ['sudo', 'systemctl', 'poweroff'],
                timeout=30
            )
        threading.Thread(target=_do_shutdown, daemon=True).start()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/system/factory-reset', methods=['POST'])
@signed_in
def factory_reset_device(self):
    """Wipe the device back to delivery state, then power it off.

    The same reset three rapid power cycles trigger, reachable from the
    settings page so recovering a device does not require SSH and the
    delivery_state.py script. Powering off at the end is deliberate: the
    panel then holds the delivery image, and the next power-up finds no
    Wi-Fi and comes back in setup mode.
    """
    refused = _refuse_during_update(self)
    if refused:
        return refused
    try:
        # Both default to keeping: a request that says nothing erases the
        # device's configuration but leaves its pictures, which is the
        # conservative half of every pair of outcomes here.
        payload = request.get_json(silent=True) or {}
        delete_memes = bool(payload.get('delete_memes'))
        delete_opsec = bool(payload.get('delete_opsec'))

        def _do_factory_reset():
            try:
                self._execute_factory_reset(delete_memes=delete_memes,
                                            delete_opsec=delete_opsec)
            except Exception as e:
                print(f'❌ Factory reset failed: {e}')
                # Fall through to the power off regardless: a half-cleared
                # device left running is worse than one that is off and
                # can be reset again from the setup portal.

            # _execute_factory_reset queues the delivery image rather than
            # drawing it, so the worker has not necessarily taken the lock
            # yet. Give it a moment to, then wait the refresh out - cutting
            # power mid-waveform is the one thing an e-ink panel must not
            # be subjected to, and this is a full-screen redraw.
            time.sleep(5)
            _wait_for_display_idle(self, 'power off', timeout=180)
            subprocess.run(['sudo', 'systemctl', 'poweroff'], timeout=30)

        threading.Thread(target=_do_factory_reset, daemon=True).start()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500

# ── SSH Key Management API ─────────────────────────────────────────────
# Marker lines that delimit the mempaper-managed section inside authorized_keys.
# All lines outside this block are never touched by the app.
_SSH_BLOCK_START = '# BEGIN mempaper-managed'
_SSH_BLOCK_END = '# END mempaper-managed'


def _ssh_block_keys(content: str) -> tuple[list, bool]:
    """Return (keys_in_block, block_found).

    If no block exists yet (first use / legacy file) block_found is False
    and we return all non-comment keys so the UI shows existing keys.
    """
    has_block = _SSH_BLOCK_START in content
    in_block = False
    all_keys: list = []
    block_keys: list = []
    for line in content.splitlines():
        s = line.strip()
        if s == _SSH_BLOCK_START:
            in_block = True
            continue
        if s == _SSH_BLOCK_END:
            in_block = False
            continue
        if s and not s.startswith('#'):
            all_keys.append(s)
            if in_block:
                block_keys.append(s)
    return (block_keys if has_block else all_keys), has_block


def _update_ssh_block(existing_content: str, valid_keys: list) -> str:
    """Splice the mempaper block into authorized_keys content.

    Lines outside the block are preserved verbatim. Only the block
    itself is replaced, so pre-existing manually-added keys are safe.
    """
    lines = existing_content.splitlines(keepends=True)
    kept: list = []
    in_block = False
    for line in lines:
        s = line.strip()
        if s == _SSH_BLOCK_START:
            in_block = True
            continue
        if s == _SSH_BLOCK_END:
            in_block = False
            continue
        if not in_block:
            kept.append(line)

    result = ''.join(kept).rstrip('\n')
    if result:
        result += '\n'
    if valid_keys:
        if result:
            result += '\n'
        result += _SSH_BLOCK_START + '\n'
        result += ''.join(k + '\n' for k in valid_keys)
        result += _SSH_BLOCK_END + '\n'
    return result


@routes.route('/api/system/ssh-keys', methods=['GET'])
@signed_in
def get_ssh_keys(self):
    """Return mempaper-managed SSH public keys from the service user's authorized_keys."""
    try:
        home_dir = os.path.expanduser('~')
        auth_keys_path = os.path.join(home_dir, '.ssh', 'authorized_keys')
        keys: list = []
        if os.path.exists(auth_keys_path):
            with open(auth_keys_path, encoding='utf-8') as f:
                content = f.read()
            keys, _ = _ssh_block_keys(content)
        return jsonify({'success': True, 'keys': keys})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/system/ssh-keys', methods=['POST'])
@signed_in
def save_ssh_keys(self):
    """Update only the mempaper-managed block in both authorized_keys files."""
    import re as _re
    SSH_KEY_RE = _re.compile(
        r'^(ssh-ed25519|ssh-rsa|ssh-dss|ecdsa-sha2-nistp(?:256|384|521)'
        r'|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)'
        r'\s+[A-Za-z0-9+/]+=*(\s+\S.*)?$'
    )
    try:
        data = request.json or {}
        raw_keys = data.get('keys', [])

        valid_keys = []
        for key in raw_keys:
            key = key.strip()
            if not key or key.startswith('#'):
                continue
            if not SSH_KEY_RE.match(key):
                return jsonify({
                    'success': False,
                    'error': f'Invalid SSH public key: {key[:50]}...'
                }), 400
            valid_keys.append(key)

        # ── Service user's own authorized_keys (no sudo needed) ───────
        # Wrapped non-fatally: ProtectSystem=strict in the service unit
        # makes the service user's home dir read-only when running under
        # systemd.  The pi-user sudo block below is what actually grants
        # SSH access; this write is best-effort.
        auth_keys_path = None
        wrote_service_user = False
        try:
            home_dir = os.path.expanduser('~')
            ssh_dir = os.path.join(home_dir, '.ssh')
            os.makedirs(ssh_dir, mode=0o700, exist_ok=True)
            auth_keys_path = os.path.join(ssh_dir, 'authorized_keys')
            existing = ''
            if os.path.exists(auth_keys_path):
                with open(auth_keys_path, encoding='utf-8') as f:
                    existing = f.read()
            new_content = _update_ssh_block(existing, valid_keys)
            with open(auth_keys_path, 'w', encoding='utf-8') as f:
                f.write(new_content)
            os.chmod(auth_keys_path, 0o600)
            wrote_service_user = True
        except OSError as own_err:
            print(f'⚠️ SSH: could not update service-user authorized_keys: {own_err}')

        # ── pi user's authorized_keys (via sudo, preserve non-mempaper keys) ──
        pi_auth_keys = '/home/pi/.ssh/authorized_keys'
        wrote_pi = False
        if auth_keys_path != pi_auth_keys:
            try:
                subprocess.run(
                    ['sudo', 'mkdir', '-p', '/home/pi/.ssh'],
                    check=True, capture_output=True, timeout=10
                )
                # Read current content first so non-mempaper keys are preserved
                cat_result = subprocess.run(
                    ['sudo', 'cat', pi_auth_keys],
                    capture_output=True, text=True, timeout=10
                )
                pi_existing = cat_result.stdout if cat_result.returncode == 0 else ''
                pi_new = _update_ssh_block(pi_existing, valid_keys)
                result = subprocess.run(
                    ['sudo', 'tee', pi_auth_keys],
                    input=pi_new, text=True, capture_output=True, timeout=10
                )
                if result.returncode == 0:
                    subprocess.run(['sudo', 'chmod', '700', '/home/pi/.ssh'],
                                   capture_output=True, timeout=10)
                    subprocess.run(['sudo', 'chmod', '600', pi_auth_keys],
                                   capture_output=True, timeout=10)
                    wrote_pi = True
                else:
                    print('⚠️ SSH: failed to write /home/pi/.ssh/authorized_keys')
            except Exception as pi_err:
                print(f'⚠️ SSH: could not update pi authorized_keys: {pi_err}')
        else:
            # Service user IS pi — the service-user write already covered this path
            wrote_pi = wrote_service_user

        if not wrote_service_user and not wrote_pi:
            return jsonify({
                'success': False,
                'error': 'Could not write authorized_keys — check service logs: sudo journalctl -u mempaper.service'
            }), 500

        return jsonify({'success': True, 'key_count': len(valid_keys)})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/system/lan-ip', methods=['GET'])
@signed_in
def get_lan_ip(self):
    """Return the device's LAN IP address."""
    import socket as _socket
    try:
        s = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        s.settimeout(2)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return jsonify({'success': True, 'ip': ip})
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500
