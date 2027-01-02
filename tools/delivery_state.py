#!/usr/bin/env python3
"""
Delivery State Script — Auslieferungszustand
=============================================
Renders a clean "factory default" dashboard image using static/memes/0.jpg as
the meme and zeroed-out placeholder values, then pushes it to the e-ink display.

Run this before shipping a device to a user:

    python tools/delivery_state.py

The script stops the mempaper service first (so the display isn't locked),
renders and shows the image, then exits.  You can then shut down the Pi safely.
"""

import os
import sys
import time
import argparse
import shutil
import json
import importlib.util
import subprocess
import signal
import glob
import datetime
import traceback
import contextlib

# ── Path setup ──────────────────────────────────────────────────────────────
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR   = os.path.dirname(SCRIPT_DIR)
sys.path.insert(0, ROOT_DIR)

from utils.mounts import root_is_readonly  # noqa: E402
# Many managers use relative paths like "config/...".
# Force project root as cwd so the script behaves the same no matter where it is launched from.
os.chdir(ROOT_DIR)

# ── Re-exec with venv Python if running under system Python ─────────────────
# Needed when script is called as "sudo python3 ..." instead of using the venv.
_VENV_PYTHON = os.path.join(ROOT_DIR, ".venv", "bin", "python3")
if os.path.exists(_VENV_PYTHON) and os.path.realpath(sys.executable) != os.path.realpath(_VENV_PYTHON):
    print(f"🔄 Re-launching with venv Python: {_VENV_PYTHON}")
    os.execv(_VENV_PYTHON, [_VENV_PYTHON] + sys.argv)

MEME_PATH        = os.path.join(ROOT_DIR, "static", "memes", "0.jpg")
OUTPUT_WEB_PATH  = os.path.join(ROOT_DIR, "cache", "delivery_web.png")
OUTPUT_EINK_PATH = os.path.join(ROOT_DIR, "cache", "delivery_eink.png")

SETUP_MODE_FLAG_PATH = os.path.join(ROOT_DIR, "cache", "setup_mode.json")
MEMPAPER_SERVICE = "mempaper.service"

REQUIRED_PYTHON_MODULES = [
    "babel",
    "PIL",
]

LOG_PATH = "/tmp/delivery_state.log"


class _Tee:
    """Mirror writes to multiple streams — used to tee stdout/stderr to a log file
    so the full run is readable after SSH disconnects during WiFi clearing."""
    def __init__(self, *streams):
        self._streams = streams
    def write(self, data):
        for s in self._streams:
            with contextlib.suppress(Exception):
                s.write(data)
    def flush(self):
        for s in self._streams:
            with contextlib.suppress(Exception):
                s.flush()
    def fileno(self):
        return self._streams[0].fileno()


def _verify_wifi_state():
    """Print what is left of saved Wi-Fi networks, to confirm the clear worked.

    The output goes to LOG_PATH as well, readable after SSH recovery.
    """
    print("📋 WiFi state verification:")
    listing = subprocess.run(
        ["nmcli", "-t", "-f", "NAME,UUID,TYPE", "connection", "show"],
        capture_output=True, text=True,
    )
    if listing.returncode == 0:
        _print_leftovers("NM WiFi profiles", [
            line.strip() for line in listing.stdout.splitlines()
            if line.strip().endswith((":wifi", ":802-11-wireless"))])
    else:
        print(f"   ⚠️  nmcli query failed: {listing.stderr.strip()}")
    _print_leftovers("NM connection files", [
        path for folder in ("/etc/NetworkManager/system-connections",
                            "/run/NetworkManager/system-connections")
        for path in _files_containing(f"{folder}/*.nmconnection", "type=wifi", "type = wifi")])
    _print_leftovers("Netplan files with a 'wifis:' section",
                     _files_containing("/etc/netplan/*.yaml", "wifis:"))


def _files_containing(pattern, *texts):
    found = []
    for path in glob.glob(pattern):
        try:
            with open(path) as f:
                content = f.read()
        except OSError:
            continue
        if any(text in content for text in texts):
            found.append(path)
    return found


def _print_leftovers(what, entries):
    if not entries:
        print(f"   ✅ {what}: none")
        return
    print(f"   ⚠️  {what} remaining: {len(entries)}")
    for entry in entries:
        print(f"      {entry}")


def is_root_user():
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _sudo(*cmd):
    base = [] if is_root_user() else ["sudo"]
    return subprocess.run(base + list(cmd), check=False, capture_output=True, text=True)


# ── Stop/start the mempaper service ─────────────────────────────────────────
def stop_service():
    result = subprocess.run(
        ["systemctl", "is-active", "--quiet", MEMPAPER_SERVICE],
        capture_output=True
    )
    if result.returncode == 0:
        print("⏹  Stopping mempaper service…")
        _sudo("systemctl", "stop", MEMPAPER_SERVICE)
        time.sleep(2)
        print("✅ Service stopped")
    else:
        print("ℹ️  mempaper service is not running — proceeding")


def clear_admin_users():
    """Remove all admin users from config (including encrypted config.sensitive.json).

    Uses ConfigManager + SecureConfigManager so the encrypted blob is properly
    rewritten without the credential keys.  After this, ``is_password_set()``
    returns False and the onboarding setup page shows the admin account creation
    form.
    """
    keys_to_remove = ["admin_users", "admin_password_hash", "admin_username"]

    try:
        from managers.config_manager import ConfigManager
        cm = ConfigManager()
    except Exception as e:
        print(f"⚠️  Could not load ConfigManager: {e}")
        return

    # get_current_config() merges plain + encrypted files → full picture
    full_cfg = cm.get_current_config()
    removed = [k for k in keys_to_remove if k in full_cfg]
    if not removed:
        print("ℹ️  No admin users found to clear")
        return

    for k in removed:
        del full_cfg[k]

    # Write directly through the secure config manager so both config.json
    # (public fields) and config.sensitive.json (encrypted fields) are updated.
    if not cm.secure_manager.save_secure_config(full_cfg):
        print("❌ Failed to persist cleared admin credentials to disk — "
              "device will still show as configured after reboot!")

    # Also update in-memory state so subsequent code sees the change
    for k in removed:
        cm.config.pop(k, None)

    print(f"✅ Cleared admin credentials: {', '.join(removed)}")


def clear_authorized_keys():
    """Remove the SSH keys added in the web settings; the operator's own survive.

    SSH reads authorized_keys on every connection, so no daemon reload is
    needed.
    """
    import pwd
    from utils.ssh_keys import PI_KEYS_PATH, clear_managed_keys, clear_managed_keys_as_root

    try:
        home = pwd.getpwnam(os.environ.get("USER", "mempaper")).pw_dir
    except KeyError:
        home = os.path.expanduser("~")
    sudo = [] if is_root_user() else ["sudo"]
    for path, clear in (
            (os.path.join(home, ".ssh", "authorized_keys"), clear_managed_keys),
            (PI_KEYS_PATH, lambda path: clear_managed_keys_as_root(path, sudo))):
        try:
            if clear(path):
                print(f"✅ Cleared mempaper SSH keys from {path}")
            else:
                print(f"ℹ️  No mempaper SSH keys found in {path}")
        except (OSError, subprocess.SubprocessError) as e:
            print(f"⚠️  Could not clear authorized_keys: {path} ({e})")


def clear_saved_wifi_connections():
    """Delete all saved client-mode WiFi profile files from disk.

    Uses the mempaper-clear-wifi wrapper with --no-reload so NM's in-memory
    state (and the active WiFi connection) is untouched — SSH stays connected.
    The .nmconnection files and any netplan wifis: section are removed from
    disk; changes take effect on next reboot.  The delivery_mode flag (written
    later in main()) ensures the app starts its hotspot immediately on that
    reboot regardless of any residual NM state.
    """
    wrapper = "/usr/local/bin/mempaper-clear-wifi"
    if not (shutil.which(wrapper) or os.path.exists(wrapper)):
        print("❌ WiFi clear wrapper not installed — run:")
        print("   sudo bash tools/install_permissions.sh mempaper")
        return

    _cmd = ([] if is_root_user() else ["sudo"]) + [wrapper, "--no-reload"]
    r = subprocess.run(_cmd, capture_output=True, text=True)
    if r.returncode == 0:
        out = (r.stdout or "").strip()
        print(f"🧹 {out}" if out else "🧹 WiFi config cleared (deferred — takes effect after reboot)")
    else:
        err = (r.stderr or r.stdout or "").strip()
        print(f"❌ WiFi clear wrapper failed: {err}")
        print("   Re-run: sudo bash tools/install_permissions.sh mempaper")


def disable_cloudinit_network_config():
    """Stop cloud-init from re-applying network config (incl. saved WiFi) on every boot.

    Raspberry Pi Imager preconfigures WiFi via a cloud-init NoCloud datasource
    seeded from /boot/firmware/, and Raspberry Pi OS deliberately re-applies
    that datasource's network config on EVERY boot (not cloud-init's usual
    one-shot behavior), so the same SD image works if moved to different
    hardware. Without this, clear_saved_wifi_connections() above is silently
    undone by cloud-init the next time the device boots, before the app's own
    "no saved networks" check ever runs.
    """
    conf_dir  = "/etc/cloud/cloud.cfg.d"
    conf_path = f"{conf_dir}/99-disable-network-config.cfg"
    _sudo("mkdir", "-p", conf_dir)
    r = subprocess.run(
        ([] if is_root_user() else ["sudo"]) + ["tee", conf_path],
        input="network: {config: disabled}\n",
        capture_output=True, text=True,
    )
    if r.returncode == 0:
        print("🧹 Disabled cloud-init network re-application (WiFi clear survives reboot now)")
    else:
        err = (r.stderr or r.stdout or "").strip()
        print(f"⚠️ Could not disable cloud-init network config: {err}")


def write_wlan0_unmanaged_override():
    """Mark wlan0 unmanaged for NetworkManager, effective next reboot.

    Removed again by mempaper_app.py once WiFi credentials are applied.
    """
    conf_dir  = "/etc/NetworkManager/conf.d"
    conf_path = f"{conf_dir}/99-mempaper-wlan0-unmanaged.conf"
    was_readonly = root_is_readonly()
    if was_readonly:
        _sudo("mount", "-o", "remount,rw", "/")
    _sudo("mkdir", "-p", conf_dir)
    r = subprocess.run(
        ([] if is_root_user() else ["sudo"]) + ["tee", conf_path],
        input="[keyfile]\nunmanaged-devices=interface-name:wlan0\n",
        capture_output=True, text=True,
    )
    if was_readonly:
        _sudo("mount", "-o", "remount,ro", "/")
    if r.returncode == 0:
        print("🧹 wlan0 pre-declared unmanaged for next boot (hotspot won't wait on NetworkManager)")
    else:
        err = (r.stderr or r.stdout or "").strip()
        print(f"⚠️ Could not write wlan0 unmanaged override: {err}")


# ── Load config ──────────────────────────────────────────────────────────────
def load_config():
    from managers.config_manager import ConfigManager
    return ConfigManager().get_current_config()


def check_runtime_dependencies():
    missing = [name for name in REQUIRED_PYTHON_MODULES if importlib.util.find_spec(name) is None]
    if not missing:
        return True

    print("❌ Missing Python dependencies:")
    for module_name in missing:
        print(f"   - {module_name}")

    print()
    print("Install requirements in your venv and retry:")
    print(f"   {os.path.join(ROOT_DIR, '.venv', 'bin', 'pip')} install -r {os.path.join(ROOT_DIR, 'requirements.txt')}")
    print("   (or: source .venv/bin/activate && pip install -r requirements.txt)")
    return False


# ── Render the delivery image ────────────────────────────────────────────────
def render_delivery_image(config):
    try:
        from utils.translations import translations_for
        from lib.image_renderer import ImageRenderer
    except ModuleNotFoundError as e:
        print(f"❌ Required module not found while loading renderer: {e}")
        print("   Install dependencies: pip install -r requirements.txt")
        sys.exit(1)

    # Light on e-ink whatever the configured theme: the onboarding QR band is
    # stamped onto this image, and that is always light.
    renderer = ImageRenderer(dict(config, eink_dark_mode=False),
                             translations_for(config.get("language", "en")))

    # Zero-out all data so no stale API values appear
    renderer._donation_data = None

    # No holiday info on delivery image — keep it clean, just the date
    renderer.get_today_btc_holiday = lambda: None

    # Genesis block data: block 0 with actual Genesis block hash
    BLOCK_HEIGHT = "0"
    BLOCK_HASH   = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"

    print(f"🎨 Rendering delivery image with {os.path.basename(MEME_PATH)}…")
    web_img, eink_img, _, _ = renderer.render_dual_images(
        block_height=BLOCK_HEIGHT,
        block_hash=BLOCK_HASH,
        mempool_api=None,
        override_content_path=MEME_PATH,
    )

    os.makedirs(os.path.dirname(OUTPUT_WEB_PATH), exist_ok=True)

    if web_img:
        web_img.save(OUTPUT_WEB_PATH)
        print(f"💾 Web preview saved → {OUTPUT_WEB_PATH}")

    if eink_img:
        eink_img.save(OUTPUT_EINK_PATH)
        print(f"💾 E-ink image saved  → {OUTPUT_EINK_PATH}")
    else:
        print("❌ E-ink image not generated — aborting display step")
        sys.exit(1)

    return OUTPUT_EINK_PATH


# ── Push to e-ink display ────────────────────────────────────────────────────
def show_on_eink(image_path):
    try:
        from display.waveshare_display import WaveshareDisplay, WAVESHARE_AVAILABLE
    except ImportError:
        print("⚠️  Waveshare library not importable — skipping hardware display")
        return

    if not WAVESHARE_AVAILABLE:
        print("⚠️  Waveshare hardware not available — skipping display step")
        return

    print("🖥️  Sending image to e-ink display (this takes ~40 s)…")
    start = time.time()

    try:
        from managers.config_manager import ConfigManager
        config_manager = ConfigManager()
        config = config_manager.config
    except Exception as e:
        print(f"⚠️  Could not load config, using defaults: {e}")
        config = {}

    display = WaveshareDisplay(config=config)
    try:
        display.display_image(image_path)
    except Exception:
        traceback.print_exc()
        print("❌ E-ink display update failed")
        sys.exit(1)
    print(f"✅ E-ink display updated in {time.time() - start:.1f} s")

    display.cleanup()


# ── Main ─────────────────────────────────────────────────────────────────────
def _open_log():
    """Mirror all output to a log file, which stays readable after clearing the
    Wi-Fi profiles has ended the SSH session."""
    try:
        log = open(LOG_PATH, "w", encoding="utf-8", buffering=1)
        log.write(f"# delivery_state.py  {datetime.datetime.now().isoformat()}\n")
        sys.stdout = _Tee(sys.__stdout__, log)
        sys.stderr = _Tee(sys.__stderr__, log)
    except Exception as e:
        print(f"⚠️  Could not open log file {LOG_PATH}: {e}")


def _disable_ufw():
    """Switch the firewall off, so that DHCP works on the setup hotspot.

    UFW's ufw-after-input chain drops UDP/67 broadcasts before any user rule
    can accept them, so dnsmasq could never reply to a DHCP DISCOVER.
    """
    print("\n🔒 Disabling UFW (prevents DHCP on setup hotspot)…")
    if not shutil.which("ufw"):
        print("ℹ️  UFW not installed — nothing to do")
        return
    r = _sudo("ufw", "disable")
    if r.returncode == 0:
        print("✅ UFW disabled")
    else:
        print(f"⚠️  ufw disable failed (non-fatal): {(r.stderr or r.stdout or '').strip()}")


def _wifi_interface():
    """The first wireless interface. Only informational in the setup mode flag."""
    net_root = "/sys/class/net"
    if os.path.isdir(net_root):
        for iface in sorted(os.listdir(net_root)):
            if os.path.isdir(os.path.join(net_root, iface, "wireless")):
                return iface
    return "wlan0"


def _write_setup_mode_flag():
    """Have the first boot start the hotspot at once.

    Without the flag the Wi-Fi recovery monitor first waits out its 90 s startup
    grace window. The app clears it after the user's setup, and fills in SSID and
    passphrase, which are random per setup session, when it raises the AP.
    """
    interface = _wifi_interface()
    try:
        with open(SETUP_MODE_FLAG_PATH, "w", encoding="utf-8") as f:
            json.dump({"enabled": True, "interface": interface}, f)
        print(f"✅ Setup mode flag pre-written → recovery monitor starts hotspot immediately on boot ({interface})")
    except OSError as e:
        print(f"⚠️  Could not write setup mode flag: {e}")


def _enable_service():
    result = subprocess.run(["systemctl", "is-enabled", "--quiet", MEMPAPER_SERVICE], capture_output=True)
    if result.returncode != 0:
        _sudo("systemctl", "enable", MEMPAPER_SERVICE)
        print("✅ mempaper.service enabled")


def main():
    parser = argparse.ArgumentParser(description="Render delivery image and prepare device for shipment")
    parser.add_argument(
        "--no-display",
        action="store_true",
        help="Skip e-ink display step (render image only)",
    )
    args = parser.parse_args()

    # Survive the SSH disconnect when Wi-Fi is cleared.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    _open_log()

    print("=" * 55)
    print("  mempaper — Auslieferungszustand / Delivery State")
    print("=" * 55)

    if not os.path.exists(MEME_PATH):
        print(f"❌ Meme image not found: {MEME_PATH}")
        sys.exit(1)
    if not check_runtime_dependencies():
        sys.exit(1)

    stop_service()
    image_path = render_delivery_image(load_config())
    if not args.no_display:
        show_on_eink(image_path)

    _disable_ufw()

    # So that the onboarding page shows the account creation form.
    print("\n🧹 Clearing admin users…")
    clear_admin_users()

    print("\n🧹 Clearing SSH authorized keys…")
    clear_authorized_keys()

    # Without saved profiles the first boot goes straight to the setup hotspot.
    print("\n🧹 Clearing saved WiFi profiles…")
    clear_saved_wifi_connections()
    disable_cloudinit_network_config()
    write_wlan0_unmanaged_override()
    _verify_wifi_state()
    _write_setup_mode_flag()
    _enable_service()

    # A power cut before the page cache is written would leave the old Wi-Fi
    # profile on disk and the flag missing.
    print("\n💾 Syncing filesystem to SD card…")
    subprocess.run(["sync"], check=False)
    print("✅ Filesystem synced — safe to power off")

    print("\n✅ Delivery state applied. Device is ready to ship.")
    print("\n   Power on → hotspot starts → e-ink shows SSID, password, and QR code.")
    print("   User scans QR, opens http://10.42.0.1:5000, enters password to set up WiFi.")
    print("\n   To shut down: sudo shutdown -h now")
    print(f"   Full run log: sudo cat {LOG_PATH}")


if __name__ == "__main__":
    main()
