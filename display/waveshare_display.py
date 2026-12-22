#!/usr/bin/python
# -*- coding:utf-8 -*-

"""
Waveshare E-Paper Display Module

This module provides direct interface to Waveshare e-paper displays
using the native Waveshare Python library instead of omni-epd.
"""

import sys
import os
from PIL import Image, ImageDraw

# Each display has its own subdirectory under display/drivers/ because their
# epdconfig.py files are incompatible (13.3E uses ctypes/CDLL, 7.3F uses spidev).
# We import each module in isolation: temporarily add its subdir to sys.path,
# import it, then remove the subdir and clear epdconfig from sys.modules so the
# next display's import gets a fresh epdconfig from its own subdir.
_drivers_base = os.path.join(os.path.dirname(__file__), 'drivers')

# (module_name, bundled_subdir, legacy_fallback_paths)
_DISPLAY_CONFIGS = [
    ('epd13in3E', 'epd13in3E', [
        os.path.expanduser('~/e-Paper/E-paper_Separate_Program/13.3inch_e-Paper_E/RaspberryPi/python/lib'),
    ]),
    ('epd7in3f', 'epd7in3f', [
        os.path.expanduser('~/e-Paper/RaspberryPi_JetsonNano/python/lib'),
        os.path.expanduser('~/e-Paper/RaspberryPi_JetsonNano/python/lib/waveshare_epd'),
    ]),
    ('epd13in3k', 'epd13in3k', []),
]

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
        gpiozero = None
    if gpiozero is None:
        spec.loader.exec_module(module)
        return
    original = gpiozero.Button
    gpiozero.Button = _ButtonAsPlainInput(gpiozero)
    try:
        spec.loader.exec_module(module)
    finally:
        gpiozero.Button = original


def _import_display_isolated(module_name, subdir, fallback_paths, _retried=False):
    """Import a display module with its own isolated epdconfig.

    Uses importlib to load the driver as a submodule of a temporary package so
    that relative imports (e.g. ``from . import epdconfig``) work correctly.
    The temporary package entries are cleaned up afterwards; only the driver
    module itself is kept in sys.modules under its original name for caching.
    """
    import importlib.util
    import types

    candidate_paths = []
    bundled = os.path.join(_drivers_base, subdir)
    if os.path.exists(bundled):
        candidate_paths.append(bundled)
    for p in fallback_paths:
        if os.path.exists(p):
            candidate_paths.append(p)

    if not candidate_paths:
        return None

    if module_name in sys.modules:
        return sys.modules[module_name]

    driver_dir = candidate_paths[0]

    # Temporary package name used to give the driver a __package__ context so
    # relative imports like "from . import epdconfig" resolve correctly.
    _pkg = f"_epd_isolated_{module_name}"

    pkg_stub = types.ModuleType(_pkg)
    pkg_stub.__path__ = [driver_dir]
    pkg_stub.__package__ = _pkg
    sys.modules[_pkg] = pkg_stub

    driver_mod = None
    try:
        # Load epdconfig first as a submodule of the temp package so that
        # "from . import epdconfig" inside the driver resolves to it.
        epdconfig_path = os.path.join(driver_dir, 'epdconfig.py')
        if os.path.exists(epdconfig_path):
            spec = importlib.util.spec_from_file_location(
                f"{_pkg}.epdconfig", epdconfig_path)
            epdconfig_mod = importlib.util.module_from_spec(spec)
            epdconfig_mod.__package__ = _pkg
            sys.modules[f"{_pkg}.epdconfig"] = epdconfig_mod
            sys.modules['epdconfig'] = epdconfig_mod
            _exec_epdconfig(spec, epdconfig_mod)
            pkg_stub.epdconfig = epdconfig_mod

        driver_path = os.path.join(driver_dir, f'{module_name}.py')
        if not os.path.exists(driver_path):
            return None

        spec = importlib.util.spec_from_file_location(
            f"{_pkg}.{module_name}", driver_path)
        driver_mod = importlib.util.module_from_spec(spec)
        driver_mod.__package__ = _pkg
        sys.modules[f"{_pkg}.{module_name}"] = driver_mod
        sys.modules[module_name] = driver_mod
        spec.loader.exec_module(driver_mod)
        return driver_mod

    except ImportError:
        sys.modules.pop(module_name, None)
        return None
    except Exception as e:
        err_str = str(e)
        print(f"⚠️ Error importing {module_name}: {e}")
        sys.modules.pop(module_name, None)
        sys.modules.pop(_pkg, None)
        sys.modules.pop(f"{_pkg}.epdconfig", None)
        sys.modules.pop(f"{_pkg}.{module_name}", None)
        # SPI device missing — /dev/spidev0.0 doesn't exist
        if isinstance(e, FileNotFoundError) and not os.path.exists('/dev/spidev0.0'):
            print(f"   SPI interface is not enabled on this Pi.")
            print(f"   Enable it and reboot: sudo raspi-config nonint do_spi 0 && sudo reboot")
        # GPIO left busy by a previously crashed worker — clean up and retry once
        elif not _retried and ('busy' in err_str.lower() or 'gpio' in err_str.lower()):
            try:
                import RPi.GPIO as GPIO
                GPIO.cleanup()
            except Exception:
                pass
            return _import_display_isolated(module_name, subdir, fallback_paths, _retried=True)
        return None
    finally:
        # Remove temporary package scaffolding; the driver itself stays cached.
        sys.modules.pop(_pkg, None)
        sys.modules.pop(f"{_pkg}.epdconfig", None)
        sys.modules.pop(f"{_pkg}.{module_name}", None)
        # Clear epdconfig so the next display's import gets its own version.
        sys.modules.pop('epdconfig', None)

WAVESHARE_AVAILABLE = False
WAVESHARE_MODULES = {}
_failed_modules = []

# Only import the configured driver to avoid GPIO conflicts between drivers
# (e.g. epd13in3E uses ctypes GPIO, epd7in3f uses RPi.GPIO — loading both causes "GPIO busy").
def _get_configured_device():
    """Read the configured device name from config to decide which driver to load."""
    try:
        import json as _json
        _cfg_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'config', 'config.json')
        with open(_cfg_path, 'r') as _f:
            _cfg = _json.load(_f)
        _dev = _cfg.get('omni_device_name', '')
        # Normalize: "waveshare_epd.epd7in3f" -> "epd7in3f"
        return _dev.split('.')[-1] if '.' in _dev else _dev
    except Exception:
        return None

_configured_device = _get_configured_device()

for _name, _subdir, _fallbacks in _DISPLAY_CONFIGS:
    # Skip drivers that aren't configured to avoid GPIO conflicts
    if _configured_device and _name != _configured_device:
        continue
    _mod = _import_display_isolated(_name, _subdir, _fallbacks)
    if _mod is not None:
        WAVESHARE_MODULES[_name] = _mod
        WAVESHARE_AVAILABLE = True
    else:
        _failed_modules.append(_name)

if not WAVESHARE_AVAILABLE:
    print(f"❌ No Waveshare EPD modules available.")
    print(f"   Run: python tools/configure_display.py")

class WaveshareDisplay:
    """Dynamic interface to Waveshare e-paper displays (7.3F and 13.3E supported)."""
    
    def __init__(self, config=None):
        """
        Initialize the Waveshare display.
        
        Args:
            config (dict, optional): Configuration dictionary
        """
        self.config = config or {}
        self.epd = None
        
        # Read display dimensions from config
        self.width = self.config.get("display_width", 800)
        self.height = self.config.get("display_height", 480)
        
        # Parse device name from config (e.g., "waveshare_epd.epd7in3f" -> "epd7in3f")
        device_name = self.config.get("omni_device_name", "epd7in3f")
        self.module_name = device_name.split('.')[-1] if '.' in device_name else device_name
        
        # Normalize module name - handle case variations (e.g., epd13in3e -> epd13in3E)
        # Create alias for lowercase variant to uppercase (the actual module name)
        if self.module_name == 'epd13in3e':  # Old config value
            self.module_name = 'epd13in3E'  # Correct module name
        
        self.enabled = self.config.get("e-ink-display-connected", True)
        
        # Determine color support based on module
        self.supports_orange = self.module_name == 'epd7in3f'  # Only 7.3F has orange
        # 13.3K is black & white only (2 colors), 13.3E is 6 colors, 7.3F is 7 colors
        if self.module_name == 'epd13in3k':
            self.color_count = 2  # Black & White only
        elif self.module_name == 'epd13in3E':
            self.color_count = 6  # Spectra 6 colors
        elif self.supports_orange:
            self.color_count = 7  # 7.3F with orange
        else:
            self.color_count = 6  # Default for other displays
        
        # Don't initialize display in constructor to avoid blocking
        # Initialize only when needed in display_image method
        if not WAVESHARE_AVAILABLE:
            print("⚠️ Waveshare library not available - display will use fallback only")
        elif not self.enabled:
            print("⚙️ E-paper display disabled in configuration")
        else:
            pass  # Display configured
        
        # Color constants from the EPD library
        if WAVESHARE_AVAILABLE and self.module_name in WAVESHARE_MODULES:
            try:
                # Get color constants from the configured module
                epd_module = WAVESHARE_MODULES[self.module_name]
                self.BLACK = getattr(epd_module, 'BLACK', 0x000000)
                self.WHITE = getattr(epd_module, 'WHITE', 0xFFFFFF)
                self.RED = getattr(epd_module, 'RED', 0xFF0000)
                self.GREEN = getattr(epd_module, 'GREEN', 0x00FF00)
                self.BLUE = getattr(epd_module, 'BLUE', 0x0000FF)
                self.YELLOW = getattr(epd_module, 'YELLOW', 0xFFFF00)
                self.ORANGE = getattr(epd_module, 'ORANGE', 0xFF8000) if self.supports_orange else None
            except:
                # Fallback to standard color values
                self.BLACK = 0x000000
                self.WHITE = 0xFFFFFF
                self.RED = 0xFF0000
                self.GREEN = 0x00FF00
                self.BLUE = 0x0000FF
                self.YELLOW = 0xFFFF00
                self.ORANGE = 0xFF8000 if self.supports_orange else None
        else:
            # Fallback color values
            self.BLACK = 0x000000
            self.WHITE = 0xFFFFFF
            self.RED = 0xFF0000
            self.GREEN = 0x00FF00
            self.BLUE = 0x0000FF
            self.YELLOW = 0xFFFF00
            self.ORANGE = 0xFF8000 if self.supports_orange else None

    def _detect_epd_methods(self):
        """
        Detect which method naming convention the EPD uses.
        Different displays use different case conventions (init vs Init, Clear vs clear).
        """
        if not self.epd:
            return
        
        # Detect init method (init vs Init)
        if hasattr(self.epd, 'Init'):
            self._init_method = 'Init'
        elif hasattr(self.epd, 'init'):
            self._init_method = 'init'
        else:
            self._init_method = None
            print(f"⚠️ No init/Init method found on EPD")
        
        # Detect clear method (Clear vs clear)
        if hasattr(self.epd, 'Clear'):
            self._clear_method = 'Clear'
        elif hasattr(self.epd, 'clear'):
            self._clear_method = 'clear'
        else:
            self._clear_method = None
        
        # Detect sleep method (sleep vs Sleep)
        if hasattr(self.epd, 'sleep'):
            self._sleep_method = 'sleep'
        elif hasattr(self.epd, 'Sleep'):
            self._sleep_method = 'Sleep'
        else:
            self._sleep_method = None
    
    def _call_epd_init(self):
        """Call the appropriate init method based on detected naming."""
        if self._init_method:
            return getattr(self.epd, self._init_method)()
        else:
            raise AttributeError(f"EPD object has no init method")
    
    def _call_epd_clear(self):
        """Call the appropriate clear method based on detected naming."""
        if self._clear_method:
            return getattr(self.epd, self._clear_method)()
        else:
            raise AttributeError(f"EPD object has no clear method")
    
    def _call_epd_sleep(self):
        """Call the appropriate sleep method based on detected naming."""
        if self._sleep_method:
            return getattr(self.epd, self._sleep_method)()
        else:
            raise AttributeError(f"EPD object has no sleep method")

    def convert_to_epd_palette(self, image):
        """
        Convert image to EPD color palette (6 or 7 colors based on display).
        
        Args:
            image (PIL.Image): Input image
            
        Returns:
            PIL.Image: Image with EPD palette
        """
        # Define color palette based on display capabilities
        if self.supports_orange:
            # 7-color palette for Waveshare 7.3F
            palette_colors = [
                (0, 0, 0),        # Black
                (255, 255, 255),  # White
                (255, 0, 0),      # Red
                (0, 255, 0),      # Green
                (0, 0, 255),      # Blue
                (255, 255, 0),    # Yellow
                (255, 165, 0),    # Orange
            ]
        else:
            # 6-color palette for Waveshare 13.3E and similar
            palette_colors = [
                (0, 0, 0),        # Black
                (255, 255, 255),  # White
                (255, 0, 0),      # Red
                (255, 255, 0),    # Yellow
                (0, 255, 0),      # Green
                (0, 0, 255),      # Blue
            ]
        
        # Create palette image
        pal_image = Image.new('P', (1, 1))
        palette_flat = []
        for color in palette_colors:
            palette_flat.extend(color)
        # Pad remaining palette entries with black
        palette_flat.extend([0, 0, 0] * (256 - len(palette_colors)))
        pal_image.putpalette(palette_flat)
        
        # Convert input to RGB if needed
        if image.mode != 'RGB':
            image = image.convert('RGB')
        
        # Quantize to 7-color palette with Floyd-Steinberg dithering
        quantized = image.quantize(palette=pal_image, dither=Image.Dither.FLOYDSTEINBERG)
        
        # Convert back to RGB for display
        return quantized.convert('RGB')

    def display_image(self, image_path, message=None, process_vertical=True,
                      full_clear=False):
        """
        Display an image on the e-paper display.

        Args:
            image_path (str): Path to the image file
            message (str, optional): Text message to overlay
            process_vertical (bool): Whether to process vertical orientation

        Returns:
            bool: True if successful, False otherwise
        """
        try:
            # Check if hardware display is available and enabled
            if not WAVESHARE_AVAILABLE:
                print(f"⚠️ display_image: WAVESHARE_AVAILABLE=False, skipping hardware update")
                return True

            if not self.enabled:
                print(f"⚠️ display_image: display disabled in config (e-ink-display-connected=False), skipping")
                return True

            # Initialize EPD hardware FIRST to get correct dimensions
            if not self.epd:
                try:
                    if self.module_name not in WAVESHARE_MODULES:
                        error_msg = f"Module {self.module_name} not in loaded modules {list(WAVESHARE_MODULES.keys())}"
                        print(f"❌ {error_msg}")
                        raise RuntimeError(error_msg)
                    
                    epd_module = WAVESHARE_MODULES[self.module_name]
                    self.epd = epd_module.EPD()

                    # Read actual display dimensions from the EPD module/object
                    # This ensures we use the correct native orientation
                    if hasattr(self.epd, 'width') and hasattr(self.epd, 'height'):
                        epd_width = self.epd.width
                        epd_height = self.epd.height
                        if (self.width, self.height) != (epd_width, epd_height):
                            self.width = epd_width
                            self.height = epd_height
                    elif hasattr(epd_module, 'EPD_WIDTH') and hasattr(epd_module, 'EPD_HEIGHT'):
                        epd_width = epd_module.EPD_WIDTH
                        epd_height = epd_module.EPD_HEIGHT
                        if (self.width, self.height) != (epd_width, epd_height):
                            self.width = epd_width
                            self.height = epd_height
                    
                    # Detect method naming convention (init vs Init, Clear vs clear, etc.)
                    self._detect_epd_methods()
                    
                except Exception as e:
                    print(f"❌ EPD initialization failed: {e}")
                    raise  # Re-raise to propagate error to caller
            
            # Now load and process the image with correct dimensions
            # Load the image
            if isinstance(image_path, str):
                img = Image.open(image_path)
            else:
                # Assume it's already a PIL Image
                img = image_path
            
            # Rotate when the rendered image's orientation is orthogonal to the
            # panel's native scan orientation (e.g. portrait render for the
            # landscape-native 7.3" panel; the 13.3" E is portrait-native and
            # needs no rotation for vertical renders). Previously hardcoded to
            # the 7.3"'s portrait size (480, 800), which silently fell through
            # to a distorting resize for any other panel/size combination.
            img_is_portrait = img.height > img.width
            panel_is_portrait = self.height > self.width
            if process_vertical and img_is_portrait != panel_is_portrait:
                # Add message overlay before rotation if provided
                if message and len(message) > 1:
                    try:
                        draw = ImageDraw.Draw(img)
                        from PIL import ImageFont
                        try:
                            font = ImageFont.truetype("arial.ttf", 36)
                        except OSError:
                            font = ImageFont.load_default()
                        draw.rectangle([(0, 0), (img.width, 75)], fill=(0, 0, 0))
                        draw.text((10, 30), message, font=font, fill=(255, 255, 255))
                    except Exception as e:
                        print(f"Warning: Could not add message overlay: {e}")

                print(f"⚙️ Rotating {img.size} image 90° to match panel orientation ({self.width}×{self.height})")
                img = img.transpose(Image.Transpose.ROTATE_90)
            
            # Ensure image is the correct size for the display
            if img.size != (self.width, self.height):
                print(f"⚙️ Resizing image from {img.size} to {self.width}×{self.height}")
                img = img.resize((self.width, self.height), Image.Resampling.LANCZOS)

            # Convert to EPD color palette (6 or 7 colors)
            img = self.convert_to_epd_palette(img)
            
            # Save processed image for debugging
            debug_path = "current_processed.png"
            img.save(debug_path)
            
            # Display on hardware
            try:
                # Initialize display
                self._call_epd_init()

                # A blanking pass costs ~31s and buys nothing on a healthy
                # panel, so the ordinary path goes straight to the image. It is
                # asked for only after a refresh that ran far outside its normal
                # duration, where the controller may need re-initialising before
                # it will drive pixels again.
                if full_clear:
                    print("🔄 Full clear pass requested — re-initialising the panel")
                    self._call_epd_clear()

                # Display the image
                buffer_data = self.epd.getbuffer(img)
                self.epd.display(buffer_data)

                # Put display to sleep
                self._call_epd_sleep()
                
                return True
                
            except Exception as e:
                import traceback
                print(f"❌ Display hardware error: {e}")
                print(f"   Error type: {type(e).__name__}")
                print(f"   Traceback:")
                traceback.print_exc()
                
                # Try to clean up if there was an error
                try:
                    if hasattr(self.epd, 'sleep') or hasattr(self.epd, 'Sleep'):
                        print(f"🔧 Attempting emergency sleep...")
                        self._call_epd_sleep()
                except Exception as cleanup_error:
                    print(f"⚠️ Cleanup also failed: {cleanup_error}")
                
                # Re-raise the original error so it's properly reported
                raise
                
        except Exception as e:
            import traceback
            print(f"❌ Display image processing error: {e}")
            print(f"   Error type: {type(e).__name__}")
            print(f"   Traceback:")
            traceback.print_exc()
            # Re-raise so the error details are captured in the worker response
            raise

    def sleep(self):
        """Put the display to sleep to save power."""
        if self.epd:
            try:
                self._call_epd_sleep()
                print("✅ Display put to sleep")
            except Exception as e:
                print(f"❌ Error putting display to sleep: {e}")

    def cleanup(self):
        """Clean up display resources."""
        if self.epd:
            try:
                if WAVESHARE_AVAILABLE and self.module_name in WAVESHARE_MODULES:
                    epd_module = WAVESHARE_MODULES[self.module_name]
                    if hasattr(epd_module, 'epdconfig'):
                        module_exit = epd_module.epdconfig.module_exit
                        # module_exit()'s signature isn't consistent across driver
                        # versions/downloads (some accept cleanup=, some take no
                        # args) - a TypeError here previously aborted cleanup
                        # entirely, which for this driver's ctypes/CDLL-based GPIO
                        # (not the standard RPi.GPIO package) can leave hardware
                        # claims stuck at the OS level across worker restarts.
                        try:
                            module_exit(cleanup=True)
                        except TypeError:
                            module_exit()
                print("✅ Display cleanup completed")
            except Exception as e:
                print(f"❌ Error during cleanup: {e}")


def main():
    """Test the Waveshare display functionality."""
    import argparse
    
    parser = argparse.ArgumentParser(description='Display image on Waveshare e-paper display')
    parser.add_argument('image_path', help='Path to image file')
    parser.add_argument('--message', help='Text message to overlay')
    parser.add_argument('--no-vertical', action='store_true', 
                       help='Skip vertical orientation processing')
    
    args = parser.parse_args()
    
    # Try to load config for proper display settings
    try:
        from managers.config_manager import ConfigManager
        config_manager = ConfigManager()
        config = config_manager.config
        print(f"✅ Loaded config: {config.get('display_width')}x{config.get('display_height')}, {config.get('omni_device_name')}")
    except Exception as e:
        print(f"⚠️  Could not load config, using defaults: {e}")
        config = {}
    
    # Create display instance with config
    display = WaveshareDisplay(config=config)
    
    try:
        # Display the image
        success = display.display_image(
            args.image_path, 
            message=args.message,
            process_vertical=not args.no_vertical
        )
        
        if success:
            print("✅ Image display completed successfully")
        else:
            print("❌ Image display failed")
            sys.exit(1)
            
    except KeyboardInterrupt:
        print("\nInterrupted by user")
    except Exception as e:
        print(f"❌ Unexpected error: {e}")
        sys.exit(1)
    finally:
        # Clean up
        display.cleanup()


if __name__ == "__main__":
    main()
