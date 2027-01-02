"""Driving Waveshare e-paper panels with the manufacturer's own Python library.

Each panel has its own folder under display/drivers/, as their epdconfig.py
files are incompatible (the 13.3" E uses ctypes, the 7.3" F uses spidev). Only
the configured one is loaded: two would fight over the same GPIO lines.
"""

import contextlib
import importlib.util
import json
import os
import sys
import types

from PIL import Image

_DRIVERS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'drivers')
_CONFIG_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            'config', 'config.json')

# Module name -> folders of a manual install, tried after the bundled one.
_FALLBACK_DIRS = {
    'epd13in3E': ['~/e-Paper/E-paper_Separate_Program/13.3inch_e-Paper_E/RaspberryPi/python/lib'],
    'epd7in3f': ['~/e-Paper/RaspberryPi_JetsonNano/python/lib',
                 '~/e-Paper/RaspberryPi_JetsonNano/python/lib/waveshare_epd'],
    'epd13in3k': [],
}

_BLACK, _WHITE, _RED = (0, 0, 0), (255, 255, 255), (255, 0, 0)
_GREEN, _BLUE, _YELLOW, _ORANGE = (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 165, 0)
_SIX_COLORS = (_BLACK, _WHITE, _RED, _YELLOW, _GREEN, _BLUE)
_SEVEN_COLORS = (_BLACK, _WHITE, _RED, _GREEN, _BLUE, _YELLOW, _ORANGE)


def _module_name(device_name):
    """The driver module of a configured device: "waveshare_epd.epd7in3f" -> "epd7in3f"."""
    name = device_name.split('.')[-1]
    return 'epd13in3E' if name == 'epd13in3e' else name


class _ButtonAsPlainInput:
    """Stands in for gpiozero.Button while a Waveshare epdconfig is loaded.

    The 7.3F epdconfig opens the panel's BUSY line as gpiozero.Button. A Button
    enables edge detection, and with the lgpio pin factory that starts a thread
    polling the line every 0.5 ms for as long as the display worker lives - on
    a Pi Zero about 17% of the CPU and a full point of load average, spent while
    the panel is idle. Button also adds a hold-watcher thread of its own.

    The driver only ever reads .value in a sleep loop (ReadBusyH), so edges are
    never used: a plain InputDevice reads the same value with neither thread.
    The file is downloaded from Waveshare by tools/configure_display.py, so the
    swap is made here, when it is loaded, rather than by editing it.
    """

    def __init__(self, gpiozero):
        self._input_device = gpiozero.InputDevice

    def __call__(self, pin=None, *, pull_up=True, active_state=None,
                 pin_factory=None, **_button_only):
        # Button's own default is pull_up=True; keep it, so a driver that
        # leaves it out still reads the same polarity.
        return self._input_device(pin, pull_up=pull_up, active_state=active_state,
                                  pin_factory=pin_factory)


def _exec_epdconfig(spec, module):
    """Run a Waveshare epdconfig module with gpiozero.Button made a plain input.

    Only for the duration of the module's own code, which is where the driver
    creates its pins; gpiozero itself is put back as it was afterwards.
    """
    try:
        import gpiozero
    except ImportError:
        spec.loader.exec_module(module)
        return
    original = gpiozero.Button
    gpiozero.Button = _ButtonAsPlainInput(gpiozero)
    try:
        spec.loader.exec_module(module)
    finally:
        gpiozero.Button = original


def _driver_dir(module_name):
    """The folder holding this driver, None if it is not installed."""
    candidates = [os.path.join(_DRIVERS_DIR, module_name),
                  *map(os.path.expanduser, _FALLBACK_DIRS[module_name])]
    return next((path for path in candidates if os.path.exists(path)), None)


def _load_submodule(package, name, path, aliases, run):
    """Load a file as package.name and register it under its aliases too."""
    spec = importlib.util.spec_from_file_location(f'{package}.{name}', path)
    module = importlib.util.module_from_spec(spec)
    module.__package__ = package
    for key in (f'{package}.{name}', *aliases):
        sys.modules[key] = module
    run(spec, module)
    return module


def _load_driver(module_name, driver_dir):
    """Load a driver as part of a temporary package.

    That resolves both of its ways to import its own epdconfig, as
    "from . import epdconfig" and as "import epdconfig". Only the driver itself
    stays in sys.modules. Returns None if its file is missing.
    """
    package = f"_epd_isolated_{module_name}"
    stub = types.ModuleType(package)
    stub.__path__ = [driver_dir]
    stub.__package__ = package
    sys.modules[package] = stub
    try:
        epdconfig_path = os.path.join(driver_dir, 'epdconfig.py')
        if os.path.exists(epdconfig_path):
            stub.epdconfig = _load_submodule(package, 'epdconfig', epdconfig_path,
                                             ('epdconfig',), _exec_epdconfig)
        driver_path = os.path.join(driver_dir, f'{module_name}.py')
        if not os.path.exists(driver_path):
            return None
        return _load_submodule(package, module_name, driver_path, (module_name,),
                               lambda spec, module: spec.loader.exec_module(module))
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    finally:
        for key in (package, f"{package}.epdconfig", f"{package}.{module_name}", 'epdconfig'):
            sys.modules.pop(key, None)


def _import_driver(module_name):
    """Import the driver of a panel. Returns None, and says why, if that fails."""
    driver_dir = _driver_dir(module_name)
    if driver_dir is None:
        return None
    for last_try in (False, True):
        try:
            return _load_driver(module_name, driver_dir)
        except ImportError:
            return None
        except Exception as e:
            print(f"⚠️ Error importing {module_name}: {e}")
            if isinstance(e, FileNotFoundError) and not os.path.exists('/dev/spidev0.0'):
                print("   SPI interface is not enabled on this Pi.")
                print("   Enable it and reboot: sudo raspi-config nonint do_spi 0 && sudo reboot")
                return None
            # GPIO lines left claimed by a worker that crashed.
            if last_try or not any(word in str(e).lower() for word in ('busy', 'gpio')):
                return None
            with contextlib.suppress(Exception):
                import RPi.GPIO as GPIO
                GPIO.cleanup()
    return None


def _configured_drivers():
    """The driver named in the config, or every known one if that cannot be read."""
    try:
        with open(_CONFIG_PATH, encoding='utf-8') as f:
            configured = _module_name(json.load(f).get('omni_device_name', ''))
    except Exception:
        configured = ''
    return [name for name in _FALLBACK_DIRS if configured in ('', name)]


WAVESHARE_MODULES = {name: module for name in _configured_drivers()
                     if (module := _import_driver(name)) is not None}
WAVESHARE_AVAILABLE = bool(WAVESHARE_MODULES)

if not WAVESHARE_AVAILABLE:
    print("❌ No Waveshare EPD modules available.")
    print("   Run: python tools/configure_display.py")


def _palette_image(colors):
    """An image carrying just these colors as its palette, for quantize()."""
    image = Image.new('P', (1, 1))
    # The unused entries repeat black, so no other color can be picked.
    image.putpalette([value for color in colors for value in color]
                     + [0, 0, 0] * (256 - len(colors)))
    return image


class WaveshareDisplay:
    """One panel, opened on the first image shown."""

    def __init__(self, config=None):
        config = config or {}
        self.width = config.get("display_width", 800)
        self.height = config.get("display_height", 480)
        self.module_name = _module_name(config.get("omni_device_name", "epd7in3f"))
        self.enabled = config.get("e-ink-display-connected", True)
        self.epd = None
        # Only the 7.3" F has orange.
        self._palette = _palette_image(_SEVEN_COLORS if self.module_name == 'epd7in3f' else _SIX_COLORS)

        if not WAVESHARE_AVAILABLE:
            print("⚠️ Waveshare library not available - display will use fallback only")
        elif not self.enabled:
            print("⚙️ E-paper display disabled in configuration")

    def _call(self, name):
        """Call a method of the driver, whose spelling (init, Init) varies by panel."""
        for spelling in (name, name.capitalize()):
            method = getattr(self.epd, spelling, None)
            if method:
                return method()
        raise AttributeError(f"EPD object has no {name} method")

    def _open(self):
        """Create the driver object and take the panel's own dimensions."""
        if self.module_name not in WAVESHARE_MODULES:
            raise RuntimeError(f"Module {self.module_name} not in loaded modules {list(WAVESHARE_MODULES)}")
        module = WAVESHARE_MODULES[self.module_name]
        self.epd = module.EPD()
        for source, width, height in ((self.epd, 'width', 'height'),
                                      (module, 'EPD_WIDTH', 'EPD_HEIGHT')):
            if hasattr(source, width) and hasattr(source, height):
                self.width, self.height = getattr(source, width), getattr(source, height)
                return

    def _fit_to_panel(self, image):
        """Turn and scale an image to the panel, and reduce it to its colors."""
        # A portrait render for the landscape-native 7.3" panel, for example.
        # The 13.3" E is portrait-native.
        if (image.height > image.width) != (self.height > self.width):
            print(f"⚙️ Rotating {image.size} image 90° to match panel orientation ({self.width}×{self.height})")
            image = image.transpose(Image.Transpose.ROTATE_90)
        if image.size != (self.width, self.height):
            print(f"⚙️ Resizing image from {image.size} to {self.width}×{self.height}")
            image = image.resize((self.width, self.height), Image.Resampling.LANCZOS)
        if image.mode != 'RGB':
            image = image.convert('RGB')
        return image.quantize(palette=self._palette, dither=Image.Dither.FLOYDSTEINBERG).convert('RGB')

    def display_image(self, image_path, full_clear=False):
        """Show an image file on the panel. Raises if that fails.

        full_clear: Blank the panel first. That costs about 31 s and does
            nothing for a healthy panel, so it is asked for only after a refresh
            far outside its normal duration, when the controller may have to be
            re-initialised before it drives pixels again.
        """
        if not WAVESHARE_AVAILABLE:
            print("⚠️ display_image: WAVESHARE_AVAILABLE=False, skipping hardware update")
            return
        if not self.enabled:
            print("⚠️ display_image: display disabled in config (e-ink-display-connected=False), skipping")
            return
        try:
            if not self.epd:
                self._open()
            with Image.open(image_path) as image:
                fitted = self._fit_to_panel(image)
            self._show(fitted, full_clear)
        except Exception as e:
            print(f"❌ Display error ({type(e).__name__}): {e}")
            raise

    def _show(self, image, full_clear):
        """Send a fitted image to the panel and put it back to sleep."""
        try:
            self._call('init')
            if full_clear:
                print("🔄 Full clear pass requested — re-initialising the panel")
                self._call('clear')
            self.epd.display(self.epd.getbuffer(image))
            self._call('sleep')
        except Exception:
            # Left awake, a panel keeps its high voltage on.
            print("🔧 Attempting emergency sleep...")
            try:
                self._call('sleep')
            except Exception as e:
                print(f"⚠️ Emergency sleep also failed: {e}")
            raise

    def cleanup(self):
        """Release the GPIO lines, which would otherwise stay claimed after exit."""
        if not self.epd:
            return
        try:
            epdconfig = getattr(WAVESHARE_MODULES[self.module_name], 'epdconfig', None)
            if epdconfig:
                # Some versions of the driver take cleanup=, some no argument.
                try:
                    epdconfig.module_exit(cleanup=True)
                except TypeError:
                    epdconfig.module_exit()
            print("✅ Display cleanup completed")
        except Exception as e:
            print(f"❌ Error during cleanup: {e}")
