#!/usr/bin/env python3
"""
Display Device Configuration Helper

Utility script to set up different e-Paper display devices.
Shows available device types and updates configuration accordingly.
For native Waveshare displays, downloads driver files automatically.
"""

import fnmatch
import glob
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
import zipfile

# Path to bundled driver directory (relative to project root)
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)
DRIVERS_DIR = os.path.join(_PROJECT_ROOT, 'display', 'drivers')

# Common device configurations with typical display dimensions
DEVICE_CONFIGS = {
    "epd13in3E": {
        "name": "Waveshare 13.3\" 6-color (Spectra 6)",
        "width": 1200,
        "height": 1600,
        "description": "13.3 inch 6-color e-ink display (recommended for mempaper)",
        "driver_files": ["epd13in3E.py", "epdconfig.py", "DEV_Config_*.so"],
    },
    "epd7in3f": {
        "name": "Waveshare 7.3\" 7-color",
        "width": 800,
        "height": 480,
        "description": "7.3 inch 7-color e-ink display",
        "driver_files": ["epd7in3f.py", "epdconfig.py"],
    },
}

# Where the drivers come from: either each file on its own, or the files (names
# or glob patterns) out of a zip.
_WAVESHARE_RAW = ("https://raw.githubusercontent.com/waveshare/e-Paper/master"
                  "/RaspberryPi_JetsonNano/python/lib/waveshare_epd/")
DRIVER_DOWNLOADS = {
    "epd13in3E": {
        "url": "https://files.waveshare.com/wiki/13.3inch%20e-Paper%20HAT%2B/13.3inch_e-Paper_E.zip",
        "files": ["epd13in3E.py", "epdconfig.py", "DEV_Config_*.so"],  # *.so: native SPI library
    },
    # The zip with this one is ~80 MB, for two small files.
    "epd7in3f": {
        "direct_files": {name: _WAVESHARE_RAW + name for name in ("epd7in3f.py", "epdconfig.py")},
    },
}


def load_config():
    config_path = os.path.join(_PROJECT_ROOT, "config", "config.json")
    try:
        with open(config_path) as f:
            return json.load(f)
    except FileNotFoundError:
        print("❌ config/config.json not found")
        return None
    except json.JSONDecodeError as e:
        print(f"❌ Invalid JSON in config/config.json: {e}")
        return None


def save_config(config):
    config_path = os.path.join(_PROJECT_ROOT, "config", "config.json")
    try:
        with open(config_path, "w") as f:
            json.dump(config, f, indent=2)
        return True
    except Exception as e:
        print(f"❌ Error saving config: {e}")
        return False


def show_current_device(config):
    if not config:
        return
    device_name = config.get("omni_device_name", "epd13in3E")
    display_enabled = config.get("e-ink-display-connected", True)
    width = config.get("display_width", 800)
    height = config.get("display_height", 480)

    print("\nCurrent Display Configuration:")
    print(f"  Device: {device_name}")
    if device_name in DEVICE_CONFIGS:
        info = DEVICE_CONFIGS[device_name]
        print(f"  Name: {info['name']}")
        print(f"  Description: {info['description']}")
    print(f"  Status: {'ENABLED' if display_enabled else 'DISABLED'}")
    print(f"  Dimensions: {width}x{height}")


def list_available_devices():
    print("\nAvailable Display Devices:")
    print("=" * 55)
    for i, (device_id, info) in enumerate(DEVICE_CONFIGS.items(), 1):
        driver_note = " [auto-install drivers]" if device_id in DRIVER_DOWNLOADS else ""
        print(f"{i:2}. {info['name']}{driver_note}")
        print(f"    ID: {device_id}")
        print(f"    Size: {info['width']}x{info['height']}")
        print(f"    {info['description']}")
        print()


def _safe_dest(base_dir, name):
    """Resolve name inside base_dir, refusing anything that escapes it.

    Names reaching here come from a zip entry or a hardcoded download table and
    are reduced to a basename first, so this cannot currently escape. Enforcing
    it at the point a file is actually written means the guarantee does not rest
    on that reduction being preserved by a later edit.
    """
    base = os.path.realpath(base_dir)
    dest = os.path.realpath(os.path.join(base, os.path.basename(name)))
    # Strictly inside: equality would let '.' resolve back to base_dir itself.
    if not dest.startswith(base + os.sep):
        raise ValueError(f"refusing to write outside {base_dir}: {name!r}")
    return dest


def _drivers_missing(device_id):
    """The driver files, by name or pattern, that are not installed yet."""
    folder = _safe_dest(DRIVERS_DIR, device_id)
    return [name for name in DEVICE_CONFIGS.get(device_id, {}).get("driver_files", [])
            if not glob.glob(os.path.join(glob.escape(folder), name))]


def _extract_files_from_zip(zip_path, target_files, dest_dir):
    """Extract files, given by name or pattern, from any folder of a zip.

    Returns the names extracted.
    """
    installed = []
    os.makedirs(dest_dir, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        # Keyed by basename, which stops a crafted zip from writing outside
        # dest_dir: '../../etc/x' becomes 'x'. Only '.' and '..' would survive
        # that and still point at a folder.
        members = {os.path.basename(member): member for member in zf.namelist()}
        for name in ('', '.', '..'):
            members.pop(name, None)
        for pattern in target_files:
            matches = [name for name in members if fnmatch.fnmatchcase(name, pattern)]
            if not matches:
                print(f"   WARNING: {pattern} not found in zip")
            for name in matches:
                with zf.open(members[name]) as src, open(_safe_dest(dest_dir, name), 'wb') as dst:
                    shutil.copyfileobj(src, dst)
            installed += matches
    return installed


def _with_retries(what, action, attempts, delay):
    """Run action until it does not raise. Returns (succeeded, its result)."""
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            print(f"   Retrying in {delay}s (attempt {attempt}/{attempts})...")
            time.sleep(delay)
        try:
            return True, action()
        except Exception as e:
            print(f"\n   ❌ {what} failed (attempt {attempt}/{attempts}): {e}")
    print("   Try again: python tools/configure_display.py")
    return False, None


def _download(url, dest, timeout):
    """Save a URL to a file, with a progress figure where the size is known."""
    with urllib.request.urlopen(url, timeout=timeout) as response, open(dest, 'wb') as f:
        total = int(response.headers.get('Content-Length') or 0)
        done = 0
        while chunk := response.read(65536):
            f.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r   Downloading... {min(100, done * 100 // total)}%", end="", flush=True)
    print()


def _download_and_extract(url, target_files, dest_dir):
    """Fetch a zip and extract the driver files from it. Returns their names."""
    with tempfile.TemporaryDirectory(dir=dest_dir) as tmp:
        zip_path = os.path.join(tmp, 'driver.zip')
        _download(url, zip_path, timeout=60)
        return _extract_files_from_zip(zip_path, target_files, dest_dir)


def install_drivers(device_id, max_retries=5, retry_delay=10):
    """Download and install the missing driver files of a display. False if that failed."""
    if device_id not in DRIVER_DOWNLOADS:
        return True
    missing = _drivers_missing(device_id)
    if not missing:
        print("   Drivers already installed.")
        return True

    source = DRIVER_DOWNLOADS[device_id]
    folder = _safe_dest(DRIVERS_DIR, device_id)
    os.makedirs(folder, exist_ok=True)

    if "url" in source:
        url = source["url"]
        print(f"   Downloading drivers from {url.split('/')[2]}...")
        _, installed = _with_retries(
            "Driver download", lambda: _download_and_extract(url, source["files"], folder),
            max_retries, retry_delay)
    else:
        installed = []
        for name, url in source["direct_files"].items():
            if name not in missing:
                continue
            print(f"   Downloading {name} from {url.split('/')[2]}...")
            ok, _ = _with_retries(f"Download of {name}",
                                  lambda url=url, name=name: _download(url, _safe_dest(folder, name), timeout=30),
                                  max_retries, retry_delay)
            if not ok:
                return False
            installed.append(name)

    for name in installed or []:
        print(f"   Installed: {os.path.join(device_id, name)}")
    return bool(installed)


def set_device(config, device_id, offline=False):
    if device_id not in DEVICE_CONFIGS:
        print(f"❌ Unknown device: {device_id}")
        return False

    info = DEVICE_CONFIGS[device_id]

    # Install drivers if needed (skip silently when offline)
    if device_id in DRIVER_DOWNLOADS:
        missing = _drivers_missing(device_id)
        if missing:
            if offline:
                print("   Skipping driver download (offline mode) — fetch via web GUI when online.")
            else:
                print(f"\nInstalling drivers for {info['name']}...")
                if not install_drivers(device_id):
                    print("   Continuing with config update anyway.")
        else:
            print("   Drivers already present.")

    config["omni_device_name"] = device_id
    # The config stores landscape dimensions, which the renderer swaps for the
    # vertical orientation. DEVICE_CONFIGS holds the panel's native ones, which
    # are portrait for some (13.3" E: 1200x1600).
    config["display_width"] = max(info["width"], info["height"])
    config["display_height"] = min(info["width"], info["height"])
    config["e-ink-display-connected"] = True

    if save_config(config):
        print(f"✅ Display device updated to: {info['name']}")
        print(f"   Device ID: {device_id}")
        print(f"   Dimensions: {config['display_width']}x{config['display_height']} (landscape convention)")
        return True

    return False


def _find_device(text):
    """The device ID for a number of the list or an ID, None if there is none."""
    if text.isdigit():
        return dict(enumerate(DEVICE_CONFIGS, 1)).get(int(text))
    return text if text in DEVICE_CONFIGS else None


def _run_command(config, args):
    """Handle the command line: a device, or a request for the list."""
    offline = "--offline" in args
    command = next((arg for arg in args if arg != "--offline"), "")
    device_id = _find_device(command)
    if device_id:
        set_device(config, device_id, offline=offline)
        return
    if command not in ("list", "show", "devices"):
        print(f"❌ Unknown device or command: {command}")
    list_available_devices()


def _ask_for_device(config):
    """Let the user pick a device until one is set or they quit."""
    while True:
        list_available_devices()
        print("Options:")
        print("  Enter device number or device ID")
        print("  'q' to quit")
        choice = input("\nSelect device: ").strip()
        if choice.lower() in ('q', 'quit', 'exit'):
            print("Goodbye!")
            return
        device_id = _find_device(choice)
        if not device_id:
            print(f"❌ Invalid selection: {choice}")
        elif set_device(config, device_id):
            print("\nRestart the application for changes to take effect:")
            print("   python serve.py")
            return


def main():
    print("mempaper Display Device Configurator")
    print("=" * 45)

    config = load_config()
    if not config:
        sys.exit(1)
    show_current_device(config)

    if len(sys.argv) > 1:
        _run_command(config, sys.argv[1:])
        return
    try:
        _ask_for_device(config)
    except (KeyboardInterrupt, EOFError):
        print("\nGoodbye!")


if __name__ == "__main__":
    main()
