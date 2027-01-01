"""Factory reset: power-cycle detection, clearing Wi-Fi profiles and user
data, and the NetworkManager overrides that reset depends on.
"""

from services.wifi import WIFI_TYPES, nmcli_rows
from utils.atomic_io import atomic_write_json
import contextlib
import json
import os
import subprocess
import time
import traceback


def _read_boot_id():
    """The kernel's id of this boot, None where there is none (not on Linux).

    Unlike a start time worked out from the uptime, it does not move when NTP
    corrects the clock.
    """
    try:
        with open('/proc/sys/kernel/random/boot_id', 'r') as f:
            return f.read().strip()
    except (OSError, ValueError):
        return None


class RecoveryMixin:
    """Factory reset: power-cycle detection, clearing Wi-Fi profiles and user"""

    def _check_power_cycle_reset(self):
        """Detect rapid power-cycling (3 reboots in 15 min) and trigger factory reset.

        Each system boot is recorded once, by its boot_id; restarts of the
        service on the same boot do not count.

        Returns True if a reset is due. The caller runs _execute_factory_reset()
        synchronously, so that Wi-Fi profiles are deleted before the Wi-Fi check
        thread starts, and skips normal startup.
        """
        now = time.time()
        # Also exposed via /api/health, so the frontend can tell an actual
        # reboot apart from a service restart.
        self._current_boot_id = boot_id = _read_boot_id()

        # A reboot triggered in the web UI does not count towards the threshold:
        # whoever did that has full access already. It still gets the refresh
        # that confirms the boot on the display.
        if os.path.exists(self.GRACEFUL_REBOOT_MARKER_PATH):
            self._remove_files([self.GRACEFUL_REBOOT_MARKER_PATH])
            print('🔄 Power-cycle reset check: skipped (reboot was triggered from the web UI)')
            self._pending_boot_refresh = True
            return False

        boot_records = self._recent_boot_records(now)
        if boot_id in boot_records:
            print('🔄 Power-cycle reset check: skipped (service restart on same boot)')
            return False
        # Without a boot_id (not on Linux) every start counts as a boot.
        boot_records[boot_id or str(int(now))] = now
        # Confirms on the display that the device is alive again.
        self._pending_boot_refresh = True
        with contextlib.suppress(OSError):
            atomic_write_json(self.BOOT_TIMESTAMPS_PATH, boot_records)

        boot_count = len(boot_records)
        print(f'🔄 Power-cycle reset check: {boot_count}/{self.POWER_CYCLE_RESET_THRESHOLD} '
              f'unique boots in {self.POWER_CYCLE_RESET_WINDOW}s window')
        if boot_count < self.POWER_CYCLE_RESET_THRESHOLD:
            return False
        print('🔄 Power-cycle reset detected - triggering factory reset...')
        self._remove_files([self.BOOT_TIMESTAMPS_PATH])
        return True

    def _recent_boot_records(self, now):
        """{boot_id: first seen} of the boots within the detection window."""
        try:
            with open(self.BOOT_TIMESTAMPS_PATH, 'r', encoding='utf-8') as f:
                records = json.load(f)
        except (ValueError, OSError):
            return {}
        # Earlier versions stored a list, or used timestamps as keys.
        if not isinstance(records, dict) or (
                records and all(k.replace('-', '').isdigit() or len(k) < 30 for k in records)):
            print('🔄 Discarding boot_timestamps in an old format')
            return {}
        return {boot: seen for boot, seen in records.items()
                if now - seen < self.POWER_CYCLE_RESET_WINDOW}

    BOOT_REFRESH_MARKER_PATH = os.path.join('cache', 'boot_refresh_pending')

    def _check_boot_refresh_marker(self):
        """Consume the one-shot marker install.sh drops before its final
        service restart, pushing a fast e-ink refresh so a completed install
        is visibly confirmed even when no reboot happened."""
        if os.path.exists(self.BOOT_REFRESH_MARKER_PATH):
            try:
                os.remove(self.BOOT_REFRESH_MARKER_PATH)
            except OSError:
                pass
            self._pending_boot_refresh = True
            print('🔄 Boot-refresh marker found — will push a fast e-ink refresh after startup')

    def _execute_factory_reset(self, delete_memes=False, delete_opsec=False):
        """Full factory reset: clear data, delete WiFi, render delivery image.

        The pictures are optional and default to staying. Everything else
        here is configuration the device can rebuild; the images are content
        nobody can get back, so removing them is asked for rather than
        assumed.

        Runs in a background thread because the delivery-state image render
        and e-ink display update take ~40-60 seconds.
        """
        try:
            # 1. Clear the credentials and the data blocks, while they are
            #    still sealed. Every write below this point is what the
            #    sealed store would normally do with it.
            print('🧹 Factory reset: clearing user data...')
            self._perform_user_data_reset()

            # 2. The rendered dashboards go before Tang does, because step 3
            #    unseals whatever is still sealed - and these are a picture
            #    of the balances just cleared above. Unsealing them would
            #    write that picture to the card in the clear, moments before
            #    it was overwritten anyway. They are replaced in step 6.
            self._remove_files([self.current_image_path,
                                self.current_webp_image_path,
                                self.current_eink_image_path])

            # 3. Now sealing can go. disable() rewrites every sealed file in
            #    the clear when the server answers, so it has to come after
            #    everything worth sealing is gone rather than before it -
            #    otherwise a reset's first act is to write the wallet
            #    addresses and admin hashes onto the card unencrypted.
            #    discard=True covers the other case: with the server away
            #    the remaining sealed files are deleted rather than left as
            #    ciphertext nothing can open.
            self._factory_reset_disable_tang()

            # 4. And the settings themselves. After the Tang disable, not
            #    before: is_enabled() reads tang_enabled out of this config,
            #    so resetting it first would make step 3 a no-op and strand
            #    both the key and anything still sealed.
            #
            #    _perform_user_data_reset clears credentials and the data
            #    blocks, which is what the setup-page reset wants, but leaves
            #    theming, the mempool host and the schedules of a configured
            #    device in place. A device going to someone else should
            #    arrive as one that was never set up.
            self._factory_reset_config()

            # 5. Clear saved WiFi profiles using the app's own nmcli wrapper
            #    (delivery_state's nmcli_cmd has different sudo handling that
            #    may silently fail inside the running service)
            print('🧹 Factory reset: clearing saved WiFi profiles...')
            self._factory_reset_clear_wifi()

            # 6. The images, if they were asked for. OPSec covers are family
            #    photos; the meme library is thousands of shipped files that
            #    would have to come back over Tor. Neither is guessed at.
            if delete_opsec:
                print('🧹 Factory reset: removing OPSec images...')
                self._factory_reset_clear_opsec()
            if delete_memes:
                print('🧹 Factory reset: removing meme images...')
                self._factory_reset_clear_memes()
            # Unconditional: the reset clears the followed accounts with the
            # rest of the config, and these images only exist because of them.
            print('🧹 Factory reset: removing Nostr images...')
            from lib.nostr_images import get_store
            get_store().clear()

            # 7. Render the delivery-state image and push via the app's display worker
            print('🎨 Factory reset: rendering delivery state image...')
            try:
                import tools.delivery_state as ds
                config = self.config_manager.get_current_config()
                image_path = ds.render_delivery_image(config)
                # The panel is not the only place the old dashboard lives.
                # cache/current_eink.png is what the boot refresh pushes to
                # the e-ink, and cache/current.png/.webp are what the web
                # dashboard serves - all three a picture of the previous
                # owner's balances. Left behind, a reset device comes back up
                # showing them; replaced, it comes back up on the delivery
                # screen, which is what a reset device should be showing.
                self._replace_cached_dashboard(ds.OUTPUT_WEB_PATH,
                                               ds.OUTPUT_EINK_PATH)
                # Use the app's own display worker (not ds.show_on_eink) to avoid
                # GPIO conflicts with the already-running display subprocess.
                if self.e_ink_enabled:
                    print('🖥️ Factory reset: pushing delivery image to e-ink...')
                    self._display_on_epaper_async(image_path, None, None, priority=True)
            except Exception as e:
                print(f'⚠️ Could not render delivery image: {e}')

            print('✅ Factory reset complete. Device is in delivery state.')

        except Exception as e:
            print(f'❌ Factory reset failed: {e}')
            import traceback
            traceback.print_exc()

    # The one meme the project ships and the reset itself depends on:
    # delivery_state renders the delivery image from it, in the step straight
    # after this one. Deleting it would break the reset that deleted it.
    _DELIVERY_MEME = '0.jpg'

    @staticmethod
    def _remove_files(paths):
        """Delete each path that exists, reporting what could not go."""
        removed = 0
        for path in paths:
            try:
                if os.path.isfile(path):
                    os.remove(path)
                    removed += 1
            except OSError as e:
                print(f'⚠️ Could not remove {path}: {e}')
        return removed

    def _factory_reset_clear_opsec(self):
        """Delete the uploaded OPSec cover photos and their thumbnails."""
        opsec_dir = os.path.join('static', 'opsec')
        paths = []
        for root in (os.path.join(opsec_dir, 'thumbs'), opsec_dir):
            if os.path.isdir(root):
                paths.extend(os.path.join(root, n) for n in os.listdir(root))
        print(f'🧹 Removed {self._remove_files(paths)} OPSec file(s)')

    def _factory_reset_clear_memes(self):
        """Delete the meme library, its thumbnails and all of its sidecars.

        The sidecars go with the images: _user_tags.json and _renames.json
        are the operator's own edits, and index.jsonl / _state_memes.jsonl
        hold the tags and descriptions of memes that came from an online
        collection.

        Everything except the delivery meme, which the next step needs.
        """
        memes_dir = os.path.join('static', 'memes')
        paths = []

        thumbs = os.path.join(memes_dir, 'thumbs')
        if os.path.isdir(thumbs):
            paths.extend(os.path.join(thumbs, n) for n in os.listdir(thumbs))

        if os.path.isdir(memes_dir):
            paths.extend(os.path.join(memes_dir, n) for n in os.listdir(memes_dir)
                         if n != self._DELIVERY_MEME)

        removed = self._remove_files(paths)
        print(f'🧹 Removed {removed} meme file(s), kept {self._DELIVERY_MEME}')

    # What the installer worked out about the hardware, which a reset has no
    # business forgetting: tools/configure_display.py writes exactly these,
    # and the defaults name a 7.3" panel. Restoring those onto a 13.3" device
    # would hand it back with the wrong driver and its display switched off.
    _HARDWARE_KEYS = ('omni_device_name', 'display_width', 'display_height',
                      'e-ink-display-connected')

    def _factory_reset_config(self):
        """Rebuild config.json from the defaults, keeping the hardware facts."""
        try:
            current = self.config_manager.get_current_config()
            fresh = self.config_manager.get_default_config()
            for key in self._HARDWARE_KEYS:
                if key in current:
                    fresh[key] = current[key]

            with self.config_manager.config_lock:
                self.config_manager.config = fresh
            self.config_manager.save_config(fresh)
            self.config.clear()
            self.config.update(fresh)
            print('⚙️ Factory reset: configuration back to defaults')
        except Exception as e:
            print('⚠️ Could not reset the configuration: ' + str(e))

    def _factory_reset_disable_tang(self):
        """Unseal everything and turn sealing off, before the config forgets it."""
        store = getattr(self, 'tang_store', None)
        if store is None or not store.is_enabled():
            return
        try:
            result = store.disable(discard=True)
            if result.get('unsealed'):
                print('🔓 Factory reset: unsealed '
                      + str(len(result['unsealed'])) + ' file(s)')
            if result.get('deleted'):
                print('🧹 Factory reset: deleted '
                      + str(len(result['deleted'])) + ' sealed file(s) that could not be opened')
        except Exception as e:
            print('⚠️ Could not disable Tang during the reset: ' + str(e))

    def _replace_cached_dashboard(self, web_path, eink_path):
        """Put the delivery screen where the cached dashboard images were.

        Written through _write_rendered_image so they are sealed if Tang is
        on, exactly as a normal render would leave them. If anything here
        fails the old images are removed instead: showing nothing is
        recoverable, showing the last owner's balances is not.
        """
        from PIL import Image
        targets = [self.current_image_path, self.current_webp_image_path,
                   self.current_eink_image_path]
        try:
            with Image.open(eink_path) as img:
                self._write_rendered_image(img.convert('RGB'),
                                           self.current_eink_image_path,
                                           format='PNG', compress_level=1)
            with Image.open(web_path) as img:
                web = img.convert('RGB')
                self._write_rendered_image(web, self.current_image_path,
                                           format='PNG', compress_level=1)
                self._write_rendered_image(web, self.current_webp_image_path,
                                           format='WEBP', quality=82, method=4)
            print('🖼️ Cached dashboard replaced with the delivery screen')
        except Exception as e:
            print(f'⚠️ Could not replace the cached dashboard: {e}')
            self._remove_files(targets)

    def _factory_reset_clear_wifi(self):
        """Delete all saved client WiFi profiles."""
        try:
            self._delete_wifi_profiles()
            self._clear_netplan_wifi()
        except Exception as e:
            print(f'⚠️ WiFi cleanup failed: {e}')
            traceback.print_exc()
        self._disable_cloudinit_network_config()
        self._write_wlan0_unmanaged_override()

    def _delete_wifi_profiles(self):
        # sudo, because system-owned profiles are not visible without it.
        listing = self._nmcli(['-t', '-f', 'NAME,UUID,TYPE', 'connection', 'show'])
        if listing is None or listing.returncode != 0:
            reason = (listing.stderr or listing.stdout or '').strip() if listing else 'command did not run'
            print(f'⚠️ WiFi cleanup: nmcli list failed: {reason}')
            return
        profiles = [(name, uuid) for name, uuid, kind in nmcli_rows(listing, 3)
                    if kind in WIFI_TYPES and not name.startswith('mempaper-setup')]
        if not profiles:
            print('ℹ️ No saved WiFi profiles to delete')
        for name, uuid in profiles:
            # By UUID as well, for the "immutable" profiles of the Pi Imager.
            result = self._nmcli(['connection', 'delete', name])
            if result is None or result.returncode != 0:
                result = self._nmcli(['connection', 'delete', 'uuid', uuid])
            if result is not None and result.returncode == 0:
                print(f'🧹 Deleted WiFi profile: {name}')
            else:
                reason = (result.stderr or result.stdout or '').strip() if result else 'no result'
                print(f'⚠️ Failed to delete WiFi profile {name} ({uuid}): {reason}')

    @staticmethod
    def _clear_netplan_wifi():
        """Take the networks out of the netplan files as well.

        Needed even when nmcli reported success: for a profile that comes from
        netplan it only removes the live object, and the next boot generates
        the same profile again from the YAML.
        """
        wrapper = '/usr/local/bin/mempaper-clear-wifi'
        if not os.path.exists(wrapper):
            print('❌ WiFi clear wrapper not installed — re-run install_permissions.sh')
            return
        result = subprocess.run(['sudo', wrapper], capture_output=True, text=True)
        if result.returncode == 0:
            print('🧹 Netplan-sourced WiFi config cleared via wrapper')
        else:
            print(f'❌ Wrapper failed: {(result.stderr or result.stdout or "").strip()}')

    def _write_net_override(self, name, path, content):
        """Write one of the two config files a WiFi reset needs, as root.

        The wrapper holds the contents itself and takes only the name. Where it
        is not installed, the sudoers set still has the grants for writing the
        file directly.
        """
        wrapper = '/usr/local/bin/mempaper-net-override'
        if os.path.exists(wrapper):
            return subprocess.run(['sudo', wrapper, name],
                                  capture_output=True, text=True, timeout=10)
        subprocess.run(['sudo', 'mkdir', '-p', os.path.dirname(path)],
                       capture_output=True, timeout=10)
        return subprocess.run(['sudo', 'tee', path], input=content,
                              capture_output=True, text=True, timeout=10)

    def _disable_cloudinit_network_config(self):
        """Stop cloud-init from re-applying network config (incl. saved WiFi) on every boot.

        Raspberry Pi Imager preconfigures WiFi via a cloud-init NoCloud
        datasource seeded from /boot/firmware/, and Raspberry Pi OS
        deliberately re-applies that datasource's network config on EVERY
        boot (not cloud-init's usual one-shot behavior) so the same SD image
        works if moved to different hardware. Without this, the WiFi clearing
        above is silently undone by cloud-init on the very next boot, before
        _has_saved_wifi_connections() ever gets a chance to see "no networks".
        """
        r = self._write_net_override(
            'cloud-init-off', '/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg',
            'network: {config: disabled}\n')
        if r.returncode == 0:
            print('🧹 Disabled cloud-init network re-application (WiFi clear survives reboot now)')
        else:
            err = (r.stderr or r.stdout or '').strip()
            print(f'⚠️ Could not disable cloud-init network config: {err}')

    def _is_root_readonly(self):
        """Check if / is mounted read-only."""
        try:
            with open('/proc/mounts') as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 4 and parts[1] == '/':
                        return 'ro' in parts[3].split(',')
        except Exception:
            pass
        return False

    def _write_wlan0_unmanaged_override(self):
        """Mark wlan0 unmanaged for NetworkManager, effective next reboot."""
        was_readonly = self._is_root_readonly()
        if was_readonly:
            subprocess.run(['sudo', 'mount', '-o', 'remount,rw', '/'], capture_output=True, timeout=10)
        r = self._write_net_override(
            'wlan0-unmanaged', self._WLAN0_UNMANAGED_CONF,
            '[keyfile]\nunmanaged-devices=interface-name:wlan0\n')
        if was_readonly:
            from utils.mounts import remount_readonly
            remount_readonly('/')
        if r.returncode == 0:
            print('🧹 wlan0 pre-declared unmanaged for next boot (hotspot won\'t wait on NetworkManager)')
        else:
            err = (r.stderr or r.stdout or '').strip()
            print(f'⚠️ Could not write wlan0 unmanaged override: {err}')

    def _remove_wlan0_unmanaged_override(self):
        """Undo _write_wlan0_unmanaged_override() and reload NM immediately."""
        if not os.path.exists(self._WLAN0_UNMANAGED_CONF):
            return
        was_readonly = self._is_root_readonly()
        if was_readonly:
            subprocess.run(['sudo', 'mount', '-o', 'remount,rw', '/'], capture_output=True, timeout=10)
        r = subprocess.run(['sudo', 'rm', '-f', self._WLAN0_UNMANAGED_CONF],
                            capture_output=True, text=True, timeout=10)
        if was_readonly:
            from utils.mounts import remount_readonly
            remount_readonly('/')
        if r.returncode != 0:
            err = (r.stderr or r.stdout or '').strip()
            print(f'⚠️ Could not remove wlan0 unmanaged override: {err}')
            return
        reload_result = subprocess.run(['sudo', 'nmcli', 'general', 'reload', 'conf'],
                                        capture_output=True, text=True, timeout=15)
        if reload_result.returncode == 0:
            print('🧹 Removed wlan0 unmanaged override and reloaded NetworkManager config')
        else:
            err = (reload_result.stderr or reload_result.stdout or '').strip()
            print(f'⚠️ Removed wlan0 unmanaged override but NM reload failed: {err}')
