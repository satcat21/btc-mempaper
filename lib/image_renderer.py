"""
Image Rendering and Display Module

This module handles all image-related operations including:
- Meme selection and loading
- Holiday information rendering
- Date localization and formatting
- Image composition and layout
- Display integration with e-Paper hardware

DUAL IMAGE GENERATION:
- Web Quality: High-quality images for web browser display (no e-ink processing)
- E-ink Quality: Optimized images with dithering and palette conversion for e-Paper display
- Use render_dual_images() to generate both versions simultaneously

COLOR SYSTEM:
- Uses ColorLUT for web-friendly vs e-ink optimized color mapping
- Named colors automatically map to appropriate RGB values for each display type
"""

import os
import sys
import random
import subprocess
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont

from utils.webp_probe_cache import cached_probe

# Probe whether PIL can decode WebP without SIGILL.
# On ARMv6 with a NEON-compiled libwebp, both encode and decode cause SIGILL
# (an uncatchable signal). Running the probe in a subprocess isolates the crash.
def _probe_webp_decode() -> bool:
    try:
        r = subprocess.run(
            [sys.executable, '-c',
             'from PIL import Image; import io; '
             'buf=io.BytesIO(); Image.new("RGB",(1,1)).save(buf,"WEBP"); '
             'buf.seek(0); Image.open(buf).load()'],
            capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False

_WEBP_PIL_DECODE_SAFE = cached_probe('decode_ok', _probe_webp_decode)

from lib.btc_holidays import btc_holidays
from utils.translations import translations as _TRANSLATIONS
from lib.btc_price_api import BitcoinPriceAPI
from lib.bitaxe_api import BitaxeAPI
from lib.wallet_balance_api import WalletBalanceAPI
from utils.technical_config import DEVICE_DIMENSIONS
from utils.number_format import (EU, format_number, format_decimal_string,
                                 normalize_style)
from lib.render.colors import ColorMixin
from lib.render.memes import MemeMixin
from lib.render.hash_frame import HashFrameMixin
from lib.render.text import TextMixin
from lib.render.formatting import FormattingMixin
from lib.render.dual_images import DualImageMixin

# ---------------------------------------------------------------------------
# Emoji support — optional pilmoji dependency with persistent disk cache.
# ---------------------------------------------------------------------------
# Loaded lazily (on first text render that actually contains emoji), not at
# module import: pilmoji pulls in the 'emoji' package's large Unicode tables,
# ~4s of import cost on a Pi Zero that's wasted on any render that never
# needs it (e.g. the setup/hotspot QR screen).
_PILMOJI_AVAILABLE = None  # None = not yet probed
_Pilmoji = None
_CachedEmojiSource = None


def _ensure_pilmoji_loaded():
    global _PILMOJI_AVAILABLE, _Pilmoji, _CachedEmojiSource
    if _PILMOJI_AVAILABLE is not None:
        return _PILMOJI_AVAILABLE

    try:
        import hashlib as _hashlib
        from pilmoji import Pilmoji as _PilmojiCls
        from pilmoji.source import TwitterEmojiSource as _TwitterEmojiSource

        class _CachedEmojiSourceCls(_TwitterEmojiSource):
            """TwitterEmojiSource with a persistent on-disk cache.

            Emoji images are downloaded once from Twitter's CDN and stored under
            ``cache/emoji_cache/``.  Subsequent renders read from disk, so the
            app works offline after a warm-up pass.
            """
            _CACHE_DIR = os.path.join("cache", "emoji_cache")

            def request(self, url: str) -> bytes:
                os.makedirs(self._CACHE_DIR, exist_ok=True)
                key = _hashlib.md5(url.encode()).hexdigest() + ".png"
                cache_file = os.path.join(self._CACHE_DIR, key)
                if os.path.exists(cache_file):
                    with open(cache_file, "rb") as fh:
                        return fh.read()
                data = super().request(url)
                try:
                    with open(cache_file, "wb") as fh:
                        fh.write(data)
                except OSError:
                    pass
                return data

        _Pilmoji = _PilmojiCls
        _CachedEmojiSource = _CachedEmojiSourceCls
        _PILMOJI_AVAILABLE = True
    except ImportError:
        _PILMOJI_AVAILABLE = False

    return _PILMOJI_AVAILABLE

COLOR_SETS = {
    "light": {
        "background": "#ffffff",
        "date_normal": "#222222",
        "date_holiday": "#b22222",
        "holiday_start": "#F7931A",
        "holiday_end": "#C62828",
        "btc_price": "#17805B",      # darker green for BTC price (was #228B22)
        "moscow_time": "#17805B",    # darker blue for Moscow time (was #4682B4)
        "hashrate": "#B89C1D",       # darker gold for Bitaxe (was #DAA520)
        "found_blocks": "#B89C1D",   # same as hashrate
        "info_header": "#222222",
        "info_value": "#222222",
        "info_unit": "#808080",
        "info_bg": "#ffffff",        # matches "background", as in dark mode
        "info_outline": "#E9ECEF",   # slightly visible frame on web, as in dark mode
        "hash_start": "#1c82c0",     # medium blue (shifted ~35% towards dark mode #4FC3F7)
        "hash_end": "#c040a8",       # pink-magenta (shifted towards pink from purple)
        "green": "#388E3C",          # Material Green (darker)
        "yellow": "#FFA000",         # Material Amber (darker)
        "orange": "#F57C00",         # Material Orange (darker)
        "red": "#C62828",            # Material Red (darker)
        "blue": "#1976D2",           # Material Blue (darker)
        "black": "#343a40",
        "wallet_balance": "#1565C0", # darker blue for wallet balance
        "fiat_balance": "#1565C0",   # darker green for fiat balance
        "donation": "#F7931A",       # Bitcoin orange for donation block
        "countdown": "#C55A00",      # dark amber-orange for supply countdown
        "halving": "#1565C0",        # deep blue for halving countdown
        "network_hashrate": "#6A1B9A",  # deep purple for network hashrate
        "network_difficulty": "#6A1B9A",  # same purple for difficulty
        "difficulty_retarget": "#00796B",  # teal for the difficulty adjustment
        "difficulty_change": "#00796B",    # same teal for the change percentage
    },
    "dark": {
        "background": "#1a1a1f",
        "date_normal": "#BA68C8",
        "date_holiday": "#09a3ba",
        "holiday_start": "#F7931A",
        "holiday_end": "#FF6F6F",
        "btc_price": "#00c896",
        "moscow_time": "#00c896",
        "hashrate": "#ffe566",
        "found_blocks": "#ffe566",
        "info_header": "#ffffff",
        "info_value": "#ffffff",
        "info_unit": "#6a6a78",
        "info_bg": "#1a1a1f",
        "info_outline": "#2a2a32",
        "hash_start": "#4FC3F7",
        "hash_end": "#BA68C8",
        'green':  "#81C784",   # Material Light Green
        'yellow': "#FFF566",   # Soft Lemon Yellow
        'orange': "#FFB347",   # Light Orange
        'red':    "#FF6F6F",   # Light/Salmon Red
        'blue':   "#4FC3F7",   # Light Sky Blue
        'black':  "#CCCCCC",
        "wallet_balance": "#09a3ba",  # lighter blue for wallet balance
        "fiat_balance": "#09a3ba",    # lighter green for fiat balance
        "donation": "#F7931A",        # Bitcoin orange for donation block
        "countdown": "#FF9E40",       # warm orange for supply countdown
        "halving": "#4FC3F7",         # sky blue for halving countdown
        "network_hashrate": "#CE93D8",   # soft purple for network hashrate
        "network_difficulty": "#CE93D8", # same soft purple for difficulty
        "difficulty_retarget": "#4DB6AC",  # light teal for the difficulty adjustment
        "difficulty_change": "#4DB6AC",    # same light teal for the change percentage
    }
}

FEE_COLOR_TONES = {
    # (light_mode, dark_mode)
    "green":   ("#4CAF50", "#8AF1DC"),   # Light Green to Material Green (high contrast)
    "yellow":  ("#FFC107", "#D0E276"),   # Bright Yellow to Material Amber (very visible)
    "orange":  ("#FF9800", "#DBD36B"),   # Light Orange to Material Orange (warm and bright)
    "red":     ("#F44336", "#D9997B"),   # Light Red to Material Red (attention-grabbing)
    "blue":    ("#2196F3", "#AD85E1"),   # Light Blue to Material Blue (excellent contrast)
    "black":   ("#BDBDBD", "#E0E0E0"),   # Light Grey to Medium Grey (high readability)
}

# For dark mode, reverse the tuple order for each color
FEE_COLOR_TONES_DARK = {
    "green":   ("#8AF1DC", "#4CAF50"),   # Light Green to Material Green (high contrast)
    "yellow":  ("#D0E276", "#FFC107"),   # Bright Yellow to Material Amber (very visible)
    "orange":  ("#DBD36B", "#FF9800"),   # Light Orange to Material Orange (warm and bright)
    "red":     ("#D9997B", "#F44336"),   # Light Red to Material Red (attention-grabbing)
    "blue":    ("#AD85E1", "#2196F3"),   # Light Blue to Material Blue (excellent contrast)
    "black":   ("#E0E0E0", "#BDBDBD"),   # Light Grey to Medium Grey (high readability)
}

# --- Layout and Block Constants (single source of truth) ---
INFO_BLOCK_HEIGHT = 60        # Height of info block
ELEMENT_MARGIN = 20           # Margin between elements/blocks
CARD_RADIUS = 15              # Corner radius for cards/blocks
SIDE_PADDING = 20             # Padding from left/right edge
TOP_PADDING = 20              # Padding from top edge
BLOCK_HEIGHT_AREA = 180       # Reserved space at bottom for block info
BLOCK_INNER_MARGIN = 10       # Space inside grey section/block
SECTION_SIDE_PADDING = SIDE_PADDING  # Alias for clarity
BLOCK_RADIUS = CARD_RADIUS            # Alias for clarity

# --- Text and Label Constants ---
LABEL_PADDING_TOP = 5         # Vertical padding above labels
LABEL_TO_VALUE_SPACING = 8    # Space between label and value
LINE_SPACING_DEFAULT = 10     # Default line spacing for wrapped text
LINE_SPACING_MULTILINE = 4    # Spacing between lines in multiline text
HOLIDAY_TITLE_DESC_GAP = 3    # Gap between holiday title and description
HOLIDAY_PADDING = 24          # Padding around holiday content

# --- Font Sizes ---
FONT_SIZE_SMALL_LABEL = 14    # Small labels
FONT_SIZE_LARGE_VALUE = 27    # Large values in info blocks
FONT_SIZE_BLOCK_VALUE = 48    # Block height value
FONT_SIZE_HOLIDAY_TITLE = 22  # Holiday title
FONT_SIZE_HOLIDAY_DESC = 18   # Holiday description

# --- Content Layout ---
STANDARD_SPACING = 20         # Standard gap between elements
MEME_RADIUS = 20              # Border radius for meme images
MEME_MIN_HEIGHT = 50          # Minimum height for meme
MEME_SIDE_MARGIN = 40         # Total horizontal margin for meme (20 per side)

# --- Info Block Offsets ---
INFO_BLOCK_VERTICAL_ADJUSTMENT = 10  # Vertical offset adjustment for info block content

# Baseline canvas size used for the original layout design. The dashboard is
# always rendered portrait; larger panels scale from this baseline.
BASE_CANVAS_WIDTH = 480
BASE_CANVAS_HEIGHT = 800

# Baseline layout constants (immutable references for dynamic scaling).
BASE_INFO_BLOCK_HEIGHT = INFO_BLOCK_HEIGHT
BASE_ELEMENT_MARGIN = ELEMENT_MARGIN
BASE_CARD_RADIUS = CARD_RADIUS
BASE_SIDE_PADDING = SIDE_PADDING
BASE_TOP_PADDING = TOP_PADDING
BASE_BLOCK_HEIGHT_AREA = BLOCK_HEIGHT_AREA
BASE_BLOCK_INNER_MARGIN = BLOCK_INNER_MARGIN
BASE_LABEL_PADDING_TOP = LABEL_PADDING_TOP
BASE_LABEL_TO_VALUE_SPACING = LABEL_TO_VALUE_SPACING
BASE_LINE_SPACING_DEFAULT = LINE_SPACING_DEFAULT
BASE_LINE_SPACING_MULTILINE = LINE_SPACING_MULTILINE
BASE_HOLIDAY_TITLE_DESC_GAP = HOLIDAY_TITLE_DESC_GAP
BASE_HOLIDAY_PADDING = HOLIDAY_PADDING
BASE_FONT_SIZE_SMALL_LABEL = FONT_SIZE_SMALL_LABEL
BASE_FONT_SIZE_LARGE_VALUE = FONT_SIZE_LARGE_VALUE
BASE_FONT_SIZE_BLOCK_VALUE = FONT_SIZE_BLOCK_VALUE
BASE_FONT_SIZE_HOLIDAY_TITLE = FONT_SIZE_HOLIDAY_TITLE
BASE_FONT_SIZE_HOLIDAY_DESC = FONT_SIZE_HOLIDAY_DESC
BASE_STANDARD_SPACING = STANDARD_SPACING
BASE_MEME_RADIUS = MEME_RADIUS
BASE_MEME_MIN_HEIGHT = MEME_MIN_HEIGHT
BASE_MEME_SIDE_MARGIN = MEME_SIDE_MARGIN
BASE_INFO_BLOCK_VERTICAL_ADJUSTMENT = INFO_BLOCK_VERTICAL_ADJUSTMENT


# Info-block selection rules

def _is_donation_entry(entry):
    return bool(entry and entry[0].__name__ == 'render_donation_block')


def _is_guaranteed_donation_entry(entry):
    if not _is_donation_entry(entry):
        return False
    _d = entry[1]
    return isinstance(_d, dict) and bool(_d.get('_guaranteed'))


def _move_donation_to_bottom(entries):
    """Keep the donation block last, so it reads as a footer rather than a stat."""
    if not entries or len(entries) <= 1:
        return list(entries)
    donation_entry = next((e for e in entries if _is_donation_entry(e)), None)
    if not donation_entry:
        return list(entries)
    return [e for e in entries if e is not donation_entry] + [donation_entry]


def _fit_entries(candidates, limit_height, height_of):
    """The candidates, in order, that fit into limit_height with margins between."""
    fitted = []
    used = 0
    for entry in candidates:
        needed = height_of(entry) + (BLOCK_MARGIN if fitted else 0)
        if used + needed <= limit_height:
            fitted.append(entry)
            used += needed
    return fitted


def _fit_info_blocks(candidates, limit_height, height_of):
    """Fit info blocks, keeping a guaranteed donation whatever else drops out."""
    if not candidates or limit_height <= 0:
        return []

    guaranteed_donation = next((e for e in candidates if _is_guaranteed_donation_entry(e)), None)
    if guaranteed_donation is None:
        return _move_donation_to_bottom(_fit_entries(candidates, limit_height, height_of))

    donation_h = height_of(guaranteed_donation)
    if donation_h >= limit_height:
        return [guaranteed_donation]
    others = [e for e in candidates if e is not guaranteed_donation]
    others_limit = max(0, limit_height - donation_h - (BLOCK_MARGIN if others else 0))
    return _fit_entries(others, others_limit, height_of) + [guaranteed_donation]


# Gap between info blocks that are stacked as a group.
BLOCK_MARGIN = 8

CURRENCY_SYMBOLS = {
    "USD": "$", "EUR": "€", "GBP": "£", "CAD": "C$",
    "CHF": "CHF", "AUD": "A$", "JPY": "¥"
}

# Config color setting (without its _light/_dark suffix) -> colors it drives.
COLOR_OVERRIDES = {
    "color_date_start": ("hash_start",),
    "color_date_end": ("hash_end",),
    "color_holiday_start": ("holiday_start",),
    "color_holiday_end": ("holiday_end",),
    "color_btc_price": ("btc_price", "moscow_time"),
    "color_bitaxe_stats": ("hashrate", "found_blocks"),
    "color_wallets": ("wallet_balance", "fiat_balance"),
    "color_donation": ("donation",),
    "color_countdown": ("countdown",),
    "color_halving": ("halving",),
    "color_network": ("network_hashrate", "network_difficulty"),
    "color_difficulty": ("difficulty_retarget", "difficulty_change"),
}


class LayoutCalculator:
    """Helper class for efficient layout calculations with consistent spacing."""
    
    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.content_width = width - (SECTION_SIDE_PADDING * 2)
        self.inner_content_width = self.content_width - (BLOCK_INNER_MARGIN * 2)
    
    def get_centered_x(self, element_width):
        """Calculate X position to center an element."""
        return (self.width - element_width) // 2
    
    def get_column_center(self, num_columns, column_index):
        """Calculate center X position for a column in multi-column layout."""
        col_width = self.width // num_columns
        return col_width * column_index + (col_width // 2)
    
    def get_text_centered_x(self, bbox, column_center=None):
        """Calculate X position to center text based on bounding box."""
        text_width = bbox[2] - bbox[0]
        if column_center is not None:
            return column_center - (text_width // 2)
        return self.get_centered_x(text_width)
    
    def get_info_block_bounds(self):
        """Get standardized bounding box for info blocks."""
        return (
            SECTION_SIDE_PADDING + BLOCK_INNER_MARGIN,
            SECTION_SIDE_PADDING + BLOCK_INNER_MARGIN,
            self.width - SECTION_SIDE_PADDING - BLOCK_INNER_MARGIN
        )
    
    def get_column_max_text_width(self, num_columns, inner_padding=2):
        """Max pixel width for value text centered in one column of a num_columns layout.

        Accounts for the outer block border (SECTION_SIDE_PADDING + BLOCK_INNER_MARGIN)
        plus an optional inner_padding cushion so text never touches the block edge.
        """
        col_width = self.width // num_columns
        col_half = col_width // 2
        block_margin = SECTION_SIDE_PADDING + BLOCK_INNER_MARGIN
        return max(0, 2 * (col_half - block_margin - inner_padding))

    def get_label_y(self, block_y):
        """Get Y position for labels in info blocks."""
        return block_y + LABEL_PADDING_TOP

    def get_value_y(self, block_y, label_height):
        """Get Y position for values in info blocks."""
        return block_y + label_height + LABEL_TO_VALUE_SPACING + LABEL_PADDING_TOP


class ImageRenderer(ColorMixin, MemeMixin, HashFrameMixin, TextMixin,
                    FormattingMixin, DualImageMixin):
    def __init__(self, config, translations):
        self.config = config
        self.t = translations
        
        # Initialize color sets with defaults and overrides
        self.color_sets = {k: v.copy() for k, v in COLOR_SETS.items()}
        
        # Override with configured colors
        for setting, names in COLOR_OVERRIDES.items():
            for mode in ("light", "dark"):
                color = f"{setting}_{mode}"
                if color in config:
                    for name in names:
                        self.color_sets[mode][name] = config[color]

        # Latest Lightning donation data (set from app before each render)
        self._donation_data = None

        self.block_fee_cache = {}  # {block_height: {'fee_data': ..., 'fee_color': ...}}
        self.last_block_height = None
        self.fee_param = config.get('fee_param', 'fastestFee')  # Default fee param

        # What each fee tier has normally cost lately, used by the relative
        # color scales to decide whether the current fee is cheap or dear.
        # Shared process-wide: this renderer is rebuilt on every config change,
        # and the window it needs is measured in weeks. None leaves
        # fee_to_colors on the absolute scale.
        try:
            from managers.fee_tier_baseline import get_shared_tier_baseline
            self.fee_baseline = get_shared_tier_baseline(
                cache_path=os.path.join("cache", "fee_tier_history.json"),
                day_path=os.path.join("cache", "fee_tier_today.json"),
            )
        except Exception as e:
            print(f"⚠️ Fee baseline unavailable: {e}")
            self.fee_baseline = None
        self.lang = config.get("language", "en")
        # Punctuation for every figure drawn. Deliberately its own setting and
        # not a consequence of self.lang - see utils/number_format.
        self.number_format = normalize_style(config.get("number_format", EU))
        
        # Determine display dimensions from device config
        # Priority: config-provided values > device lookup > smart defaults
        device_name = config.get("omni_device_name", "")
        
        if "display_width" in config and "display_height" in config:
            # Use explicit config values if provided (backwards compatibility)
            self.display_width = config.get("display_width", 800)
            self.display_height = config.get("display_height", 480)
        elif device_name and device_name in DEVICE_DIMENSIONS:
            # Look up dimensions from device specifications
            self.display_width, self.display_height = DEVICE_DIMENSIONS[device_name]
        else:
            # Smart defaults: always store landscape-native dimensions (1600x1200).
            # _apply_layout_settings swaps them for the portrait canvas.
            self.display_width = 1600
            self.display_height = 1200
        
        self.block_height_area_base = config.get("block_height_area", BASE_BLOCK_HEIGHT_AREA)
        self.e_ink_enabled = config.get("e-ink-display-connected", True)
        self._last_fee = None
        self._last_block_height = None
        
        # Initialize default state (will be overridden during rendering)
        self._apply_layout_settings()
        
        self.meme_dir = os.path.join("static", "memes")
        self.opsec_dir = os.path.join("static", "opsec")

        # Meme file list + metadata cache (avoids re-scanning 4000+ files on every call)
        self._meme_cache_files = []          # sorted list of image filenames
        self._meme_cache_stems = set()       # filename stems (no extension) for quick lookup
        self._meme_cache_meta = {}           # stem -> list of searchable strings
        self._meme_cache_tags = {}           # stem -> list of tag strings (for display/editing)
        self._meme_cache_api_tags = {}       # stem -> list of API-sourced tags (read-only)
        self._meme_cache_stem_to_file = {}   # stem -> actual filename on disk
        self._meme_cache_ts = 0.0            # last rebuild timestamp
        self._meme_cache_dir_mtime = None    # meme folder mtime at last rebuild
        self._MEME_CACHE_TTL = 86400         # seconds before auto-refresh (24h; mutations invalidate immediately)
        self._recent_memes = []              # last N meme paths to avoid repeats
        self._RECENT_MEMES_MAX = 50          # remember this many recent selections
        self._holiday_rr_index = {}          # round-robin index per date key (MM-DD)
        # Sampling *without* replacement: every meme is shown once before any is
        # shown twice. Plain random.choice over 4800 memes still repeats ~3x a day
        # (birthday paradox) and only reaches ~60% of the library in a month.
        # Holds filenames already used in the current cycle; cleared when exhausted.
        self._meme_cycle_seen = set()
        self._holiday_cycle_seen = {}        # keyword-signature -> set of used stems
        self._imagemagick_available = None   # cached check; None = not yet tested

        self.font_regular = os.path.join("static", "fonts", "Roboto-Regular.ttf")
        self.font_bold = os.path.join("static", "fonts", "Roboto-Bold.ttf")
        self.font_mono = os.path.join("static", "fonts", "IBMPlexMono-Bold.ttf")
        self.font_block_height = os.path.join("static", "fonts", "RobotoCondensed-ExtraBold.ttf")
        self._font_cache = {}  # Cache loaded font objects by (path, size)
        self.block_height_area = self.block_height_area_base
        
        # Color palette for 7-color e-Paper display
        # Using the same bright, intense colors as omni-epd configuration for consistency
        # This matches the palette_filter in waveshare_epd.epd7in3f.ini
        self.palette = [
            0, 0, 0,        # black
            255, 255, 255,  # white  
            0, 255, 0,      # intense green (same as omni-epd)
            0, 0, 255,      # intense blue (same as omni-epd)
            255, 0, 0,      # intense red (same as omni-epd)
            255, 255, 0,    # intense yellow (same as omni-epd)
            255, 128, 0,    # intense orange (same as omni-epd)
        ] + [0, 0, 0] * (256 - 7)  # fill rest with black

        # Initialize API clients
        self.btc_price_api = BitcoinPriceAPI(config)
        self.bitaxe_api = BitaxeAPI(config)
        self.wallet_api = WalletBalanceAPI(config)
        # Every price on the image comes from one client, so that one cached
        # response answers the price block and the wallet's fiat value alike.
        self.wallet_api.price_api = self.btc_price_api

    def _open_image_robust(self, path: str) -> 'Image.Image':
        """Open an image file, falling back to ImageMagick when PIL lacks codec support.

        On ARMv6 (Pi Zero 1WH), PIL's WebP decode causes SIGILL (uncatchable signal).
        For .webp files on ARMv6 we skip PIL entirely and go straight to ImageMagick,
        which runs in a subprocess so a SIGILL inside convert cannot kill the main process.

        Raises if all attempts fail.
        """
        ext = os.path.splitext(path)[1].lower()
        pil_err = None
        needs_fallback = ext in ('.webp', '.avif', '.heic', '.heif')

        # Skip PIL for WebP on ARMv6 — SIGILL cannot be caught by try/except.
        if _WEBP_PIL_DECODE_SAFE or not needs_fallback:
            try:
                return Image.open(path)
            except Exception as e:
                if not needs_fallback:
                    raise
                pil_err = e

        # Reach here when: PIL failed for a special format, OR ARMv6 WebP (PIL skipped).
        # ImageMagick runs in a subprocess — safe even if libwebp SIGILLs inside convert.
        if self._imagemagick_available is None:
            try:
                import subprocess as _sp
                r = _sp.run(['convert', '--version'], capture_output=True, timeout=5)
                self._imagemagick_available = (r.returncode == 0)
            except Exception:
                self._imagemagick_available = False

        if not self._imagemagick_available:
            if pil_err:
                raise pil_err
            raise RuntimeError(
                f"PIL skipped for {ext} on ARMv6 and ImageMagick is not available — "
                f"install imagemagick: sudo apt-get install imagemagick"
            )

        import subprocess as _sp, tempfile as _tf
        tmp_fd, tmp_path = _tf.mkstemp(suffix='.png')
        os.close(tmp_fd)
        try:
            result = _sp.run(
                ['convert', path, tmp_path],
                capture_output=True, timeout=30
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"ImageMagick convert failed: {result.stderr.decode(errors='replace')}"
                )
            img = Image.open(tmp_path)
            img.load()  # force full decode before temp file is removed
            print(f"⚙️ Loaded {ext} via ImageMagick fallback: {os.path.basename(path)}")
            return img
        except Exception as im_err:
            pil_msg = f"PIL error: {pil_err}; " if pil_err else "PIL skipped (ARMv6); "
            raise RuntimeError(f"{pil_msg}ImageMagick fallback error: {im_err}") from im_err
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _get_font(self, font_path, size):
        """Get a cached font object, loading from disk only on first request."""
        key = (font_path, size)
        font = self._font_cache.get(key)
        if font is None:
            font = ImageFont.truetype(font_path, size)
            self._font_cache[key] = font
        return font

    def _shrink_font_to_fit(self, font_path, texts, max_width, start_size, min_size=10):
        """Return the largest font at or below start_size where every string in *texts*
        fits within max_width pixels.  Falls back to min_size if nothing fits."""
        for size in range(start_size, min_size - 1, -1):
            font = self._get_font(font_path, size)
            if all((font.getbbox(t)[2] - font.getbbox(t)[0]) <= max_width for t in texts):
                return font
        return self._get_font(font_path, min_size)

    # ------------------------------------------------------------------
    # Emoji support helpers
    # ------------------------------------------------------------------

    def _draw_text_with_emoji(self, draw, xy, text, font, fill):
        """Draw *text* at *xy* with full emoji support via pilmoji.

        Emoji images are fetched from Twitter's CDN on first use and cached to
        ``cache/emoji_cache/`` so subsequent renders work offline.
        Falls back to plain ``draw.text()`` when pilmoji is unavailable or the
        text contains no emoji, so existing non-emoji rendering is unaffected.
        """
        if not self._has_emoji(text):
            draw.text(xy, text, font=font, fill=fill)
            return
        if not _ensure_pilmoji_loaded():
            draw.text(xy, text, font=font, fill=fill)
            return
        try:
            image = draw._image  # PIL semi-public attribute, stable across versions
            with _Pilmoji(image, source=_CachedEmojiSource) as pilmoji:
                pilmoji.text(xy, text, fill=fill, font=font)
        except Exception:
            # Graceful fallback: render without emoji (shows .notdef placeholder)
            draw.text(xy, text, font=font, fill=fill)

    def _get_resolution_scale(self):
        """Return the scale factor relative to the baseline 480x800 canvas."""
        base_w, base_h = BASE_CANVAS_WIDTH, BASE_CANVAS_HEIGHT

        sx = self.width / max(base_w, 1)
        sy = self.height / max(base_h, 1)

        # Keep uniform scaling to preserve proportions.
        return max(0.75, min(3.0, min(sx, sy)))

    def _scale_px(self, value, min_value=1):
        """Scale a pixel value using the current UI scale."""
        return max(min_value, int(round(value * self.ui_scale)))

    def _scale_font_size(self, value, min_value=8):
        """Scale font size using the current UI scale."""
        return max(min_value, int(round(value * self.ui_scale)))

    def _apply_scaled_layout_constants(self):
        """Apply resolution-scaled layout constants used throughout rendering."""
        global INFO_BLOCK_HEIGHT, ELEMENT_MARGIN, CARD_RADIUS, SIDE_PADDING, TOP_PADDING
        global BLOCK_HEIGHT_AREA, BLOCK_INNER_MARGIN, SECTION_SIDE_PADDING, BLOCK_RADIUS
        global LABEL_PADDING_TOP, LABEL_TO_VALUE_SPACING, LINE_SPACING_DEFAULT, LINE_SPACING_MULTILINE
        global HOLIDAY_TITLE_DESC_GAP, HOLIDAY_PADDING
        global FONT_SIZE_SMALL_LABEL, FONT_SIZE_LARGE_VALUE, FONT_SIZE_BLOCK_VALUE
        global FONT_SIZE_HOLIDAY_TITLE, FONT_SIZE_HOLIDAY_DESC
        global STANDARD_SPACING, MEME_RADIUS, MEME_MIN_HEIGHT, MEME_SIDE_MARGIN
        global INFO_BLOCK_VERTICAL_ADJUSTMENT

        INFO_BLOCK_HEIGHT = self._scale_px(BASE_INFO_BLOCK_HEIGHT, min_value=32)
        ELEMENT_MARGIN = self._scale_px(BASE_ELEMENT_MARGIN, min_value=8)
        CARD_RADIUS = self._scale_px(BASE_CARD_RADIUS, min_value=6)
        SIDE_PADDING = self._scale_px(BASE_SIDE_PADDING, min_value=8)
        TOP_PADDING = self._scale_px(BASE_TOP_PADDING, min_value=8)
        BLOCK_HEIGHT_AREA = self._scale_px(BASE_BLOCK_HEIGHT_AREA, min_value=100)
        BLOCK_INNER_MARGIN = self._scale_px(BASE_BLOCK_INNER_MARGIN, min_value=4)
        SECTION_SIDE_PADDING = SIDE_PADDING
        BLOCK_RADIUS = CARD_RADIUS

        LABEL_PADDING_TOP = self._scale_px(BASE_LABEL_PADDING_TOP, min_value=2)
        LABEL_TO_VALUE_SPACING = self._scale_px(BASE_LABEL_TO_VALUE_SPACING, min_value=3)
        LINE_SPACING_DEFAULT = self._scale_px(BASE_LINE_SPACING_DEFAULT, min_value=4)
        LINE_SPACING_MULTILINE = self._scale_px(BASE_LINE_SPACING_MULTILINE, min_value=2)
        HOLIDAY_TITLE_DESC_GAP = self._scale_px(BASE_HOLIDAY_TITLE_DESC_GAP, min_value=1)
        HOLIDAY_PADDING = self._scale_px(BASE_HOLIDAY_PADDING, min_value=10)

        FONT_SIZE_SMALL_LABEL = self._scale_font_size(BASE_FONT_SIZE_SMALL_LABEL, min_value=10)
        FONT_SIZE_LARGE_VALUE = self._scale_font_size(BASE_FONT_SIZE_LARGE_VALUE, min_value=16)
        FONT_SIZE_BLOCK_VALUE = self._scale_font_size(BASE_FONT_SIZE_BLOCK_VALUE, min_value=24)
        FONT_SIZE_HOLIDAY_TITLE = self._scale_font_size(BASE_FONT_SIZE_HOLIDAY_TITLE, min_value=14)
        FONT_SIZE_HOLIDAY_DESC = self._scale_font_size(BASE_FONT_SIZE_HOLIDAY_DESC, min_value=12)

        STANDARD_SPACING = self._scale_px(BASE_STANDARD_SPACING, min_value=8)
        MEME_RADIUS = self._scale_px(BASE_MEME_RADIUS, min_value=6)
        MEME_MIN_HEIGHT = self._scale_px(BASE_MEME_MIN_HEIGHT, min_value=24)
        MEME_SIDE_MARGIN = self._scale_px(BASE_MEME_SIDE_MARGIN, min_value=16)
        INFO_BLOCK_VERTICAL_ADJUSTMENT = self._scale_px(BASE_INFO_BLOCK_VERTICAL_ADJUSTMENT, min_value=2)

        # block_height_area may be user-configured; scale from its configured base value.
        self.block_height_area = self._scale_px(self.block_height_area_base, min_value=100)

    def _apply_layout_settings(self):
        """
        Apply width/height/layout settings for the portrait canvas.
        Updates self.width, self.height and self.layout.

        display_width/display_height hold the panel's landscape-native
        dimensions, so they are swapped here: a 800x480 panel renders 480x800.
        """
        self.width, self.height = self.display_height, self.display_width  # 480x800

        # Update resolution-aware scale and derived layout constants.
        self.ui_scale = self._get_resolution_scale()
        self._apply_scaled_layout_constants()
        
        # Re-initialize layout calculator for the new dimensions
        self.layout = LayoutCalculator(self.width, self.height)

    def _block_fee_cache_compat(self):
        """
        Compatibility wrapper for legacy _block_fee_cache structure.
        Returns a dict with 'current' and 'previous' keys for block fee cache.
        """
        # Numeric sort, not the default one. These keys are strings - the
        # render path stores str(api_block_height) - so plain sorted() compares
        # them lexicographically, and "highest" stops meaning highest as soon as
        # the digit count changes: at block 1000000, '999999' would sort last
        # and the gradient would read a stale tip. Non-numeric keys sort first
        # so they can never be mistaken for the tip.
        def _as_height(key):
            try:
                return (1, int(key))
            except (TypeError, ValueError):
                return (0, 0)

        block_heights = sorted(self.block_fee_cache.keys(), key=_as_height)
        cache = {}
        if block_heights:
            cache['current'] = {
                'height': block_heights[-1],
                'fee_data': self.block_fee_cache[block_heights[-1]].get('fee_data', {})
            }
            if len(block_heights) > 1:
                cache['previous'] = {
                    'height': block_heights[-2],
                    'fee_data': self.block_fee_cache[block_heights[-2]].get('fee_data', {})
                }
            else:
                cache['previous'] = cache['current']
        else:
            cache['current'] = {'height': None, 'fee_data': {}}
            cache['previous'] = {'height': None, 'fee_data': {}}
        return cache

    @property
    def _block_fee_cache(self):
        return self._block_fee_cache_compat()
    def _get_fee_for_parameter(self, block_height, fee_param=None):
        """
        Retrieve the fee value for a given block height and fee parameter.
        """
        fee_param = fee_param or self.fee_param
        block_entry = self.block_fee_cache.get(block_height, {})
        if block_entry is None:
            block_entry = {}
            
        fee_data = block_entry.get('fee_data', {})
        if fee_data is None:
            fee_data = {}
            
        return fee_data.get(fee_param, None)

    def _update_block_fee_cache(self, block_height, fee_data, fee_color):
        """
        Record the latest fee reading against the block height it was taken at.

        The entry for the height on screen is rewritten whenever a fresher
        reading arrives, not just when the block changes. Fees move within a
        block, and the label under the height already follows them; freezing the
        entry at block arrival left the gradient coloring a number that had
        stopped being true - up to ten minutes stale, and the one thing the
        color must agree with is the figure printed beneath it.

        Once the next block lands this height stops being written and becomes
        the top of the gradient, holding the last fee seen during it - which is
        exactly what the bottom of the display was showing a block ago, so the
        two ends read as one movement rather than two unrelated samples.
        """
        # Ensure block_height is always a string (hashable)
        if isinstance(block_height, dict):
            block_height = str(block_height)

        # Ensure fee_data is a dict
        if fee_data is None:
            fee_data = {}

        # An empty reading never displaces a usable one: a single timed-out fee
        # fetch would otherwise blank the gradient to grey until the next block.
        if not fee_data and self.block_fee_cache.get(block_height, {}).get('fee_data'):
            return

        self.block_fee_cache[block_height] = {
            'fee_data': fee_data,
            'fee_color': fee_color
        }
        # Two heights are all the gradient needs; drop anything older.
        if len(self.block_fee_cache) > 2:
            oldest = sorted(self.block_fee_cache.keys())[0]
            del self.block_fee_cache[oldest]
        self.last_block_height = block_height

    # ...existing code...
    
    # --- Info Block Data Fetchers ---
    def fetch_btc_price(self):
        """
        Fetch current BTC price and calculate Moscow time using the dedicated API client.
        Returns: dict with price info or None on failure.
        """
        return self.btc_price_api.fetch_btc_price()

    def fetch_bitaxe_stats(self):
        """
        Fetch Bitaxe hashrate and valid blocks using the dedicated API client.
        Returns: dict with hashrate and valid blocks info or None on failure.
        """
        return self.bitaxe_api.fetch_bitaxe_stats()

    # --- Info Block Renderers ---
    def _render_stat_block(self, draw, block_y, columns, web_quality):
        """Draw one info card: a header above a value, in one or two columns.

        columns: a (header, value, color name) tuple per column. All values
        share the largest font size at which each of them fits its column.
        Returns the y position below the card.
        """
        bounds = self.layout.get_info_block_bounds()
        draw.rounded_rectangle(
            [(bounds[0], block_y), (bounds[2], block_y + INFO_BLOCK_HEIGHT)],
            radius=BLOCK_RADIUS,
            fill=self.get_color("info_bg", web_quality),
            outline=self.get_color("info_outline", web_quality),
            width=4
        )

        font_header = self._get_font(self.font_regular, FONT_SIZE_SMALL_LABEL)
        font_value = self._shrink_font_to_fit(
            self.font_bold, [value for _, value, _ in columns],
            self.layout.get_column_max_text_width(len(columns)), FONT_SIZE_LARGE_VALUE
        )
        first_header = font_header.getbbox(columns[0][0])
        header_y = self.layout.get_label_y(block_y)
        value_y = self.layout.get_value_y(block_y, first_header[3] - first_header[1])

        for i, (header, value, color) in enumerate(columns):
            center = self.layout.get_column_center(len(columns), i)
            x = self.layout.get_text_centered_x(font_header.getbbox(header), center)
            draw.text((x, header_y), header, font=font_header, fill=self.get_color("info_header", web_quality))
            x = self.layout.get_text_centered_x(font_value.getbbox(value), center)
            draw.text((x, value_y), value, font=font_value, fill=self.get_color(color, web_quality))

        return block_y + INFO_BLOCK_HEIGHT + ELEMENT_MARGIN

    def render_btc_price_block(self, draw, info_block_y, font_label, font_value, price_data, web_quality=False):
        """Render BTC price (left) and Moscow time (right)."""
        if price_data is None or price_data.get("error"):
            return info_block_y

        currency = price_data["currency"]
        price = price_data.get("currency_price", price_data.get("price_in_selected_currency", 0))
        moscow_time = price_data["moscow_time"]

        if self.config.get("moscow_time_unit", "sats") == "hour":
            moscow_header = self.t.get("moscow_time", "Moscow time")
            moscow_text = f"{moscow_time // 100:02d}:{moscow_time % 100:02d}"
        else:
            moscow_header = f"1 {currency} ="
            moscow_text = f"{self._format_number(moscow_time, 0)} sats"

        price_text = f"{CURRENCY_SYMBOLS.get(currency, currency)} {self._format_number(price, 0)}"
        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("btc_price", "BTC price"), price_text, "btc_price"),
            (moscow_header, moscow_text, "moscow_time"),
        ], web_quality)

    def render_bitaxe_block(self, draw, info_block_y, font_label, font_value, bitaxe_data, web_quality=False):
        """Render Bitaxe hashrate (left) and valid blocks or best difficulty (right)."""
        if bitaxe_data is None or bitaxe_data.get("error"):
            return info_block_y

        online_devices = bitaxe_data.get("miners_online", 0)
        total_devices = bitaxe_data.get("miners_total", 0)
        hashrate_header = self.t.get("total_hashrate", f"Bitaxe Hashrate ({online_devices}/{total_devices})")
        hashrate_text = f"{self._format_number(bitaxe_data.get('total_hashrate_ths', 0), 2)} TH/s"

        if self.config.get("bitaxe_display_mode", "blocks") == "difficulty":
            right_header = self.t.get("best_difficulty", "Best Difficulty")
            best = bitaxe_data.get("best_difficulty", 0)
            for scale, suffix in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k")):
                if best >= scale:
                    right_text = f"{self._format_number(best / scale, 2)}{suffix}"
                    break
            else:
                right_text = self._format_number(best, 0)
        else:
            right_header = self.t.get("valid_blocks", "Valid blocks found")
            right_text = str(bitaxe_data.get("valid_blocks", 0))

        return self._render_stat_block(draw, info_block_y, [
            (hashrate_header, hashrate_text, "hashrate"),
            (right_header, right_text, "found_blocks"),
        ], web_quality)

    # --- Bitcoin Supply / Halving / Network helpers ---

    _MAX_SUPPLY_BTC = 20999999.97690000
    _HALVING_INTERVAL = 210000
    _GENESIS_SUBSIDY_SATS = 5000000000  # 50 BTC in satoshis
    _TARGET_BLOCK_SECONDS = 600.0  # what every retarget steers the pace back to
    _MIN_PACE_SECONDS = 240.0      # below this a pace reading is noise, not hashrate
    _MAX_PACE_SECONDS = 1200.0     # above this likewise; the 2021 drop reached ~840 s

    @staticmethod
    def _compute_supply_stats(height):
        """Compute BTC circulating supply, remaining, and % mined from block height."""
        subsidy = ImageRenderer._GENESIS_SUBSIDY_SATS
        total_sats = 0
        h = int(height) if height else 0
        for epoch in range(64):
            start = epoch * ImageRenderer._HALVING_INTERVAL
            end = (epoch + 1) * ImageRenderer._HALVING_INTERVAL
            if h <= start:
                break
            blocks_in_epoch = min(h, end) - start
            total_sats += blocks_in_epoch * subsidy
            subsidy //= 2
            if subsidy == 0:
                break
        circulating_btc = total_sats / 1e8
        remaining_btc = ImageRenderer._MAX_SUPPLY_BTC - circulating_btc
        pct_mined = (circulating_btc / ImageRenderer._MAX_SUPPLY_BTC) * 100
        return {
            "circulating_btc": circulating_btc,
            "remaining_btc": remaining_btc,
            "pct_mined": pct_mined,
        }

    @staticmethod
    def _epoch_pace_seconds(network_data):
        """Average seconds per block for the current difficulty epoch, or None.

        Prefers mempool's `adjustedTimeAvg` over the raw `timeAvg`: a fresh epoch
        averages over only a handful of blocks, so `timeAvg` routinely reads 15-20
        min/block in the hours after a retarget.

        Readings outside 4-20 min are rejected rather than clamped, so the caller
        falls back to the target pace instead of anchoring on a figure no plausible
        hashrate swing produces. The bounds stay wide enough for real events — the
        2021 hashrate drop reached about 14 min.
        """
        for key in ("adjustedTimeAvg", "timeAvg"):
            ms = network_data.get(key)
            if ms and ImageRenderer._MIN_PACE_SECONDS <= ms / 1000.0 <= ImageRenderer._MAX_PACE_SECONDS:
                return ms / 1000.0
        return None

    @staticmethod
    def _compute_halving_stats(height, network_data=None):
        """Compute next halving block, blocks remaining, estimated date from block height.

        Only the blocks left in the current difficulty epoch are projected at the
        network's current pace; everything past the next retarget is projected at the
        600 s the retarget algorithm targets. Extrapolating the current pace all the
        way to the halving would amplify epoch-local jitter into months — there are
        ~44 retargets left, and each one pulls the pace back to 600 s. This also caps
        the blast radius of a bad pace reading at the ~2016 blocks it applies to.

        The halving block is not on a retarget boundary (1,050,000 = 2016 x 520 +
        1,680), but that does not matter here: the alignment of future epochs is
        irrelevant when every one of them is projected at the same target pace.
        """
        from datetime import datetime, timedelta
        h = int(height) if height else 0
        current_epoch = h // ImageRenderer._HALVING_INTERVAL
        next_halving_block = (current_epoch + 1) * ImageRenderer._HALVING_INTERVAL
        blocks_remaining = next_halving_block - h

        epoch_blocks, epoch_pace = 0, ImageRenderer._TARGET_BLOCK_SECONDS
        if network_data:
            epoch_pace = ImageRenderer._epoch_pace_seconds(network_data) or epoch_pace
            epoch_blocks = network_data.get("epochRemainingBlocks") or 0
            # Once the halving is nearer than the next retarget the current pace
            # governs the whole estimate, which is exactly what we want there.
            epoch_blocks = max(0, min(int(epoch_blocks), blocks_remaining))

        seconds_remaining = (
            epoch_blocks * epoch_pace
            + (blocks_remaining - epoch_blocks) * ImageRenderer._TARGET_BLOCK_SECONDS
        )
        estimated_date = datetime.now() + timedelta(seconds=seconds_remaining)
        days_remaining = seconds_remaining / 86400.0
        hours_remaining = seconds_remaining / 3600.0
        return {
            "next_halving_block": next_halving_block,
            "blocks_remaining": blocks_remaining,
            "days_remaining": days_remaining,
            "hours_remaining": hours_remaining,
            "estimated_date": estimated_date,
        }

    def _format_number(self, value, decimals=0):
        """Format a number the way number_format asks - see utils/number_format.

        Not derived from the display language: the two are independent, and
        deriving one from the other is what had an English device drawing
        62.923 above 0.51 TH/s.
        """
        return format_number(value, decimals, self.number_format)

    def _format_pct_mined(self, pct):
        """Format percentage mined with enough decimals to never show 100% prematurely."""
        for decimals in range(2, 11):
            formatted = f"{pct:.{decimals}f}"
            if formatted != f"{100.0:.{decimals}f}":
                return f"{format_decimal_string(formatted, self.number_format)}%"
        formatted = f"{pct:.10f}"
        return f"{format_decimal_string(formatted, self.number_format)}%"

    # Largest first. Mainnet passed 900 EH/s in 2026, so ZH/s is the next tier the
    # network block will actually need; a Bitaxe reports at the bottom of the table.
    _HASHRATE_UNITS = (
        (1e24, "YH/s"),
        (1e21, "ZH/s"),
        (1e18, "EH/s"),
        (1e15, "PH/s"),
        (1e12, "TH/s"),
        (1e9, "GH/s"),
        (1e6, "MH/s"),
        (1e3, "kH/s"),
    )

    def _format_hashrate(self, hs):
        """Format hash rate (H/s) as human-readable string (ZH/s, EH/s, TH/s, ...)."""
        for scale, unit in ImageRenderer._HASHRATE_UNITS:
            if hs >= scale:
                return f"{self._format_number(hs / scale, 2)} {unit}"
        return f"{self._format_number(hs, 0)} H/s"

    def _format_difficulty(self, d):
        """Format mining difficulty as human-readable string (T, G, M)."""
        if d >= 1e12:
            return f"{self._format_number(d / 1e12, 2)} T"
        if d >= 1e9:
            return f"{self._format_number(d / 1e9, 2)} G"
        if d >= 1e6:
            return f"{self._format_number(d / 1e6, 2)} M"
        return f"{self._format_number(d, 0)}"

    def render_countdown_block(self, draw, info_block_y, font_label, font_value, countdown_data, web_quality=False):
        """Render BTC supply countdown block: remaining BTC (left) and % mined (right)."""
        if countdown_data is None or countdown_data.get("error"):
            return info_block_y

        remaining_text = f"{self._format_number(countdown_data.get('remaining_btc', 0), 2)} BTC"
        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("btc_remaining", "BTC Remaining"), remaining_text, "countdown"),
            (self.t.get("pct_mined", "% Mined"),
             self._format_pct_mined(countdown_data.get("pct_mined", 0)), "countdown"),
        ], web_quality)

    def render_halving_block(self, draw, info_block_y, font_label, font_value, halving_data, web_quality=False):
        """Render next halving block: estimated date (left) and days/hours countdown (right)."""
        if halving_data is None or halving_data.get("error"):
            return info_block_y

        estimated_date = halving_data.get("estimated_date")
        date_text = "—"
        if estimated_date:
            try:
                date_text = self.format_localized_date(estimated_date)
            except Exception:
                date_text = estimated_date.strftime("%d %b %Y")

        hours_remaining = halving_data.get("hours_remaining", 0)
        if hours_remaining < 24:
            countdown_header = self.t.get("halving_hours_left", "Hours Until Halving")
            countdown_text = f"{self._format_number(hours_remaining, 1)}h"
        else:
            countdown_header = self.t.get("halving_days_left", "Days Until Halving")
            countdown_text = f"{self._format_number(halving_data.get('days_remaining', 0), 0)}d"

        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("halving_date", "Next Halving"), date_text, "halving"),
            (countdown_header, countdown_text, "halving"),
        ], web_quality)

    def render_network_block(self, draw, info_block_y, font_label, font_value, network_data, web_quality=False):
        """Render global network hashrate (left) and current difficulty (right)."""
        if network_data is None or network_data.get("error"):
            return info_block_y

        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("network_hashrate", "Network Hashrate"),
             self._format_hashrate(network_data.get("currentHashrate", 0)), "network_hashrate"),
            (self.t.get("network_difficulty", "Difficulty"),
             self._format_difficulty(network_data.get("currentDifficulty", 0)), "network_difficulty"),
        ], web_quality)

    def render_difficulty_block(self, draw, info_block_y, font_label, font_value, network_data, web_quality=False):
        """Render the difficulty retarget: blocks to go (left) and the change it
        is heading for (right).

        Fed by the same network_data the network and halving blocks use, so it
        costs no extra request. It renders on the difficulty-adjustment fields
        alone and ignores the `error` marker, which only ever means the separate
        hashrate lookup failed.

        The estimate moves as the epoch progresses - it is what the remaining
        blocks would do at the pace of the ones already mined - so it is shown
        with a sign and two decimals rather than as a settled number.
        """
        if not network_data:
            return info_block_y

        remaining = network_data.get("epochRemainingBlocks")
        change = network_data.get("difficultyChange")
        if remaining is None and change is None:
            return info_block_y

        blocks_unit = self.t.get("blocks_unit", "blocks")
        remaining_text = (f"{self._format_number(remaining, 0)} {blocks_unit}"
                          if remaining is not None else "—")
        # Always signed: without it a retarget downwards reads as one upwards.
        change_text = f"{change:+.2f}%" if change is not None else "—"
        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("difficulty_retarget", "Retarget In"), remaining_text, "difficulty_retarget"),
            (self.t.get("difficulty_change", "Difficulty Change"), change_text, "difficulty_change"),
        ], web_quality)

    def _build_donation_header_text(self, amount_sats: int, timestamp: str, mode: str = None) -> str:
        """Build localized donation header text used for measure + render passes."""
        display_mode = mode if mode is not None else self.config.get("donation_display_mode", "latest")
        lang = self.config.get("language", "en")
        t = _TRANSLATIONS.get(lang, _TRANSLATIONS["en"])

        if display_mode == "highest":
            header_mode = t.get("donation_mode_highest", "Largest donation")
        elif display_mode == "auto":
            # In auto mode show the actual label (latest or largest) for the donation being displayed
            effective = None
            if self._donation_data and isinstance(self._donation_data, dict):
                effective = self._donation_data.get("_effective_mode")
            if effective == "highest":
                header_mode = t.get("donation_mode_highest", "Largest donation")
            else:
                header_mode = t.get("donation_mode_latest", "Latest donation")
        else:
            header_mode = t.get("donation_mode_latest", "Latest donation")

        if timestamp:
            try:
                from datetime import datetime as _dt2, timezone
                from babel.dates import format_datetime
                dt = _dt2.fromisoformat(timestamp)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                dt_local = dt.astimezone()
                if lang == "de":
                    timestamp_text = format_datetime(dt_local, "HH:mm 'Uhr', dd.MM.yyyy", locale="de")
                elif lang == "es":
                    timestamp_text = format_datetime(dt_local, "dd/MM/yyyy HH:mm 'h'", locale="es")
                elif lang == "fr":
                    timestamp_text = format_datetime(dt_local, "dd/MM/yyyy HH:mm 'h'", locale="fr")
                elif lang == "it":
                    timestamp_text = format_datetime(dt_local, "dd/MM/yyyy HH:mm", locale="it")
                elif lang == "en":
                    timestamp_text = format_datetime(dt_local, "MM/dd/yyyy h:mm a", locale="en_US")
                else:
                    timestamp_text = format_datetime(dt_local, "dd.MM.yyyy HH:mm", locale=lang)
            except Exception:
                timestamp_text = timestamp.replace("T", " ")[:16]
        else:
            timestamp_text = "—"

        amount_formatted = self._format_number(amount_sats, 0)
        amount_text = f"{amount_formatted} Sat" if amount_sats == 1 else f"{amount_formatted} Sats"
        return f"{header_mode}: {amount_text} ({timestamp_text})"

    def _measure_donation_block_layout(self, donation_data, font_label, font_value):
        """Measure donation block geometry and choose largest 2-line body font that fits width."""
        amount_sats = donation_data.get("amount_sats", 0)
        message = donation_data.get("message", "") or ""
        timestamp = donation_data.get("timestamp", "")

        _ib_left = SIDE_PADDING + BLOCK_INNER_MARGIN + 2
        _ib_right = self.width - SIDE_PADDING - BLOCK_INNER_MARGIN - 2
        content_width = max(20, _ib_right - _ib_left - self._scale_px(12, min_value=4))
        content_center_x = (_ib_left + _ib_right) // 2

        try:
            font_small_label = self._get_font(self.font_regular, FONT_SIZE_SMALL_LABEL)
        except Exception:
            font_small_label = font_label

        header_text = self._build_donation_header_text(amount_sats, timestamp)
        min_header_size = self._scale_font_size(8, min_value=8)
        header_font_size = FONT_SIZE_SMALL_LABEL
        header_font = font_small_label
        while header_font_size > min_header_size:
            try:
                trial = self._get_font(self.font_regular, header_font_size)
            except Exception:
                trial = font_small_label
            if trial.getlength(header_text) <= content_width:
                header_font = trial
                break
            header_font_size -= 1

        header_bbox = header_font.getbbox(header_text)
        header_h = header_bbox[3] - header_bbox[1]
        header_top_offset = self.layout.get_label_y(0)

        msg = message.strip() if message.strip() else "—"
        max_lines = 2
        min_size = self._scale_font_size(8, min_value=8)
        two_line_max_size = max(min_size, self._scale_font_size(27, min_value=12))
        # Max body font matches info block large value size so single-line
        # donation blocks have the same height as other info blocks.
        start_size = max(min_size, self._scale_font_size(FONT_SIZE_LARGE_VALUE, min_value=12))
        line_gap = self._scale_px(3, min_value=1)

        content_font = None
        lines = None
        line_h = 0
        chosen_size = None
        for size in range(start_size, min_size - 1, -1):
            try:
                f = self._get_font(self.font_bold, size)
            except Exception:
                f = font_value
            wrapped = ImageRenderer._wrap_text_to_lines(msg, f, content_width, max_lines)
            if wrapped is None:
                continue
            bb_line = f.getbbox("Ag")
            line_h = bb_line[3] - bb_line[1]
            content_font = f
            lines = wrapped
            chosen_size = size
            break

        if content_font is None or not lines:
            try:
                content_font = self._get_font(self.font_bold, min_size)
            except Exception:
                content_font = font_value
            lines = ImageRenderer._wrap_text_truncated(msg, content_font, content_width, max_lines)
            bb_line = content_font.getbbox("Ag")
            line_h = bb_line[3] - bb_line[1]
            chosen_size = min_size

        # If body needs multiple lines, cap max font size to 27 and re-wrap at that size.
        if len(lines) > 1 and chosen_size is not None and chosen_size > two_line_max_size:
            try:
                content_font = self._get_font(self.font_bold, two_line_max_size)
            except Exception:
                content_font = font_value
            lines = ImageRenderer._wrap_text_to_lines(msg, content_font, content_width, max_lines)
            if lines is None:
                lines = ImageRenderer._wrap_text_truncated(msg, content_font, content_width, max_lines)
            bb_line = content_font.getbbox("Ag")
            line_h = bb_line[3] - bb_line[1]

        body_h = len(lines) * line_h + (len(lines) - 1) * line_gap
        body_top_gap = self._scale_px(4, min_value=2)
        bottom_pad = self._scale_px(6, min_value=2)
        block_height = max(INFO_BLOCK_HEIGHT, header_top_offset + header_h + body_top_gap + body_h + bottom_pad)

        return {
            "content_center_x": content_center_x,
            "content_width": content_width,
            "header_text": header_text,
            "header_font": header_font,
            "header_h": header_h,
            "header_top_offset": header_top_offset,
            "line_gap": line_gap,
            "content_font": content_font,
            "lines": lines,
            "line_h": line_h,
            "body_top_gap": body_top_gap,
            "block_height": block_height,
        }

    def _get_info_block_height(self, block_fn, block_data, font_label, font_value):
        """Return dynamic height for variable-size blocks, defaulting to INFO_BLOCK_HEIGHT."""
        if block_fn == self.render_donation_block and block_data:
            layout = self._measure_donation_block_layout(block_data, font_label, font_value)
            return layout["block_height"]
        return INFO_BLOCK_HEIGHT

    def _estimate_max_info_blocks(self, meme_path, block_height=None):
        """
        Estimate how many info blocks can fit below the meme in
        prioritize_large_scaled_meme=True layout.  Only reads the meme header.

        Returns:
            -1  on any error → caller should treat as "all blocks fit"
             0  when the meme fills all available space
            >0  estimated number of blocks that fit
        """
        if not meme_path or not os.path.exists(meme_path):
            return -1
        try:
            with self._open_image_robust(meme_path) as img:
                meme_w, meme_h = img.size
        except Exception:
            return -1

        # Estimate where the date text ends (y=20, bbox[3] ≈ font descent)
        try:
            date_text = self.get_localized_date(block_height)
            opt_size = self.get_optimal_date_font_size(date_text)
            font = self._get_font(self.font_bold, opt_size)
            bbox = font.getbbox(date_text)
            date_bottom_y = 20 + bbox[3] + 5
        except Exception:
            date_bottom_y = 70  # conservative fallback

        hash_frame_y = self.height - self.block_height_area + 3
        available = hash_frame_y - date_bottom_y
        min_gaps = 2 * STANDARD_SPACING  # top + bottom gap around meme
        max_meme_h = max(0, available - min_gaps)

        aspect = meme_w / meme_h
        max_w = self.width - 40
        scaled_w = min(max_w, int(max_meme_h * aspect))
        scaled_h = int(scaled_w / aspect)
        if scaled_h > max_meme_h:
            scaled_h = max_meme_h

        # 3 gaps: above meme, meme→blocks, blocks→hash frame
        space_for_blocks = (available - scaled_h) - 3 * STANDARD_SPACING
        if space_for_blocks <= 0:
            return 0

        # Approximate block unit: INFO_BLOCK_HEIGHT + ~10 px margin between blocks
        block_unit = INFO_BLOCK_HEIGHT + 10
        return max(0, int(space_for_blocks // block_unit))

    def _info_blocks_can_fit(self, meme_path, block_height=None):
        """Return True when at least one info block fits below the meme."""
        return self._estimate_max_info_blocks(meme_path, block_height) != 0

    def _preselect_info_blocks(self, meme_path, block_height=None):
        """
        For prioritize_large_scaled_meme=True layouts: estimate which block
        types will be shown and return them in random display order so the
        caller can fetch only the necessary data.

        Returns:
            None  — default layout (all enabled blocks always shown)
            []    — meme fills screen, no info blocks
            list  — randomly-ordered type strings, e.g. ['network', 'price']
        """
        import random as _random

        if not self.config.get("prioritize_large_scaled_meme", False):
            return None  # default layout always shows all blocks

        config = self.config
        _donation_data_self = getattr(self, '_donation_data', None)
        _donation_guaranteed = (
            isinstance(_donation_data_self, dict)
            and bool(_donation_data_self.get('_guaranteed'))
            and config.get("show_donation_block", False)
        )

        enabled = []
        if config.get("show_btc_price_block", True):       enabled.append('price')
        if config.get("show_countdown_block", True):        enabled.append('countdown')
        if config.get("show_halving_block", True):          enabled.append('halving')
        if config.get("show_network_block", True):          enabled.append('network')
        if config.get("show_difficulty_block", True):       enabled.append('difficulty')
        if config.get("show_bitaxe_block", True):           enabled.append('bitaxe')
        if config.get("show_wallet_balances_block", True):  enabled.append('wallet')
        # Non-guaranteed donation competes in the random pool; guaranteed is handled below
        if not _donation_guaranteed and config.get("show_donation_block", False) and _donation_data_self:
            enabled.append('donation')

        max_n = self._estimate_max_info_blocks(meme_path, block_height)

        if _donation_guaranteed:
            # Always include donation even if the meme fills the screen (renderer reserves space).
            # Other blocks are selected randomly and donation is rendered last.
            if max_n < 0:
                max_n = len(enabled)
            _random.shuffle(enabled)
            enabled_no_donation = [b for b in enabled if b != 'donation']
            selected = enabled_no_donation[:min(max_n, len(enabled_no_donation))] + ['donation']
            if len(selected) > 1 and 'donation' in selected:
                selected = [b for b in selected if b != 'donation'] + ['donation']
            return selected

        if not enabled:
            return []
        if max_n == 0:
            return []
        if max_n < 0:
            max_n = len(enabled)

        _random.shuffle(enabled)
        selected = enabled[:min(max_n, len(enabled))]
        if len(selected) > 1 and 'donation' in selected:
            selected = [b for b in selected if b != 'donation'] + ['donation']
        return selected

    def render_donation_block(self, draw, info_block_y, font_label, font_value, donation_data, web_quality=False):
        """Render a Lightning donation info block with adaptive 2-line body and dynamic height."""
        if not donation_data:
            return info_block_y

        layout = self._measure_donation_block_layout(donation_data, font_label, font_value)
        block_height = layout["block_height"]

        block_bounds = self.layout.get_info_block_bounds()
        draw.rounded_rectangle(
            [(block_bounds[0], info_block_y),
             (block_bounds[2], info_block_y + block_height)],
            radius=BLOCK_RADIUS,
            fill=self.get_color("info_bg", web_quality),
            outline=self.get_color("info_outline", web_quality),
            width=4
        )

        text_y = info_block_y + layout["header_top_offset"]
        header_bbox = layout["header_font"].getbbox(layout["header_text"])
        header_x = self.layout.get_text_centered_x(header_bbox, layout["content_center_x"])
        draw.text((header_x, text_y), layout["header_text"], font=layout["header_font"], fill=self.get_color("info_header", web_quality))

        start_y = text_y + layout["header_h"] + layout["body_top_gap"]
        for i, line in enumerate(layout["lines"]):
            # Use emoji-aware width for correct centering when line contains emoji
            if self._has_emoji(line):
                line_w = self._emoji_aware_getlength(line, layout["content_font"])
                x = layout["content_center_x"] - int(line_w) // 2
            else:
                bb = layout["content_font"].getbbox(line)
                x = self.layout.get_text_centered_x(bb, layout["content_center_x"])
            self._draw_text_with_emoji(
                draw,
                (x, start_y + i * (layout["line_h"] + layout["line_gap"])),
                line,
                font=layout["content_font"],
                fill=self.get_color("donation", web_quality)
            )

        return info_block_y + block_height + ELEMENT_MARGIN

    def render_wallet_balances_block(self, draw, info_block_y, font_label, font_value, balance_data, web_quality=False):
        """Render the watched balance, with its fiat value beside it when shown."""
        # Defensive: Ensure balance_data is a dict and not a list
        if not isinstance(balance_data, dict) or balance_data.get("error"):
            return info_block_y

        total_btc = balance_data.get("total_btc", 0)
        unit = balance_data.get("unit", "BTC")
        if unit.lower() == "sats":
            balance_text = self._format_number(int(total_btc * 1e8), 0)
        else:
            balance_text = format_decimal_string(f"{total_btc:.8f}", self.number_format)
        columns = [(f"{self.t.get('total_balance', 'Total balance')} ({unit})", balance_text, "wallet_balance")]

        if balance_data.get("show_fiat", False):
            currency = balance_data.get("fiat_currency", "USD")
            fiat_value = balance_data.get("total_fiat")
            decimals = 0 if currency == "JPY" and fiat_value is not None else 2
            fiat_text = f"{CURRENCY_SYMBOLS.get(currency, currency)} {self._format_number(fiat_value or 0, decimals)}"
            columns.append((self.t.get("fiat_value", "Fiat value"), fiat_text, "fiat_balance"))

        return self._render_stat_block(draw, info_block_y, columns, web_quality)


    

    def _get_holiday_description_layout(self, text):
        """Pick font size and wrapping so holiday description stays compact and readable.

        Target at most 2 lines on all screen sizes for better aesthetics.
        """
        text = (text or "").strip()
        if not text:
            font_desc = self._get_font(self.font_regular, FONT_SIZE_HOLIDAY_DESC)
            return font_desc, [""]

        max_lines = 2
        inner_pad = max(self._scale_px(12, min_value=6), HOLIDAY_PADDING // 2)
        max_text_width = max(120, self.width - (2 * (SECTION_SIDE_PADDING + BLOCK_INNER_MARGIN + inner_pad)))

        base_size = FONT_SIZE_HOLIDAY_DESC
        min_size = max(10, int(round(base_size * 0.6)))

        for font_size in range(base_size, min_size - 1, -1):
            font_desc = self._get_font(self.font_regular, font_size)
            lines = self._wrap_text_to_lines(text, font_desc, max_text_width, max_lines)
            if lines is not None:
                if len(lines) > 1:
                    lines = self._balance_lines(text, font_desc, max_text_width)
                return font_desc, lines

        # Last resort: keep max line count and truncate with ellipsis.
        fallback_font = self._get_font(self.font_regular, min_size)
        fallback_lines = self._wrap_text_truncated(text, fallback_font, max_text_width, max_lines)
        return fallback_font, fallback_lines

    @staticmethod
    def _balance_lines(text, font, max_width):
        """Re-wrap text so that multi-line results have similar pixel widths.

        Tries every possible word-boundary split point and picks the one that
        minimises the difference between the longest and shortest line, while
        still fitting within max_width.
        """
        words = text.split()
        if len(words) <= 1:
            return [text]

        best_lines = None
        best_diff = float('inf')

        for split in range(1, len(words)):
            line1 = " ".join(words[:split])
            line2 = " ".join(words[split:])
            w1 = font.getlength(line1)
            w2 = font.getlength(line2)
            if w1 > max_width or w2 > max_width:
                continue
            diff = abs(w1 - w2)
            if diff < best_diff:
                best_diff = diff
                best_lines = [line1, line2]

        if best_lines is not None:
            return best_lines
        # Fallback: greedy wrap (should not happen since caller already verified fit)
        return [text]

    def get_today_btc_holiday(self):
        """
        Get Bitcoin holiday information for today in the configured language.
        
        Returns:
            dict or None: Holiday information or None if no holiday today
        """
        today_key = datetime.now().strftime("%m-%d")
        holiday_list = btc_holidays.get(today_key)

        if holiday_list and isinstance(holiday_list, list) and len(holiday_list) > 0:
            # Round-robin across multiple entries for the same date
            idx = self._holiday_rr_index.get(today_key, 0)
            holiday = holiday_list[idx % len(holiday_list)]
            self._holiday_rr_index[today_key] = idx + 1

            if holiday and self.lang in holiday:
                return holiday[self.lang]
            elif holiday and "en" in holiday:
                return holiday["en"]  # fallback to English

        return None
    
    def get_fee_and_block_info(self, mempool_api=None):
        """
        Get current transaction fees and block info from mempool API.
        Returns:
            tuple: (configured_fee, block_height) or (None, None) if failed
        """
        if mempool_api is None:
            print("⚠️ No mempool_api instance provided")
            return None, None
        try:
            fee_parameter = self.config.get("fee_parameter", "minimumFee")
            configured_fee = mempool_api.get_configured_fee(fee_parameter)
            block_height = mempool_api.get_tip_height()
            if configured_fee is not None and block_height is not None:
                return configured_fee, int(block_height)
            else:
                print("⚠️ Failed to get complete fee and block info")
                return None, None
        except Exception as e:
            print(f"⚠️ Error getting fee info: {e}")
            return None, None


    def draw_centered(self, draw, text, y, font, fill="black"):
        """Draw text centered horizontally at specified y position.
        
        Args:
            draw (ImageDraw): PIL drawing context
            text (str): Text to draw
            y (int): Y position
            font (ImageFont): Font to use
            fill (str or tuple): Text color
            
        Returns:
            int: Y position after text (for next element)
        """
        bbox = font.getbbox(text)
        text_height = bbox[3] - bbox[1]
        x = self.layout.get_text_centered_x(bbox)
        draw.text((x, y), text, font=font, fill=fill)
        return y + text_height + LINE_SPACING_DEFAULT

    
    def _open_layout_meme(self, shared_data):
        """The image for this layout, fully decoded, or None.

        When the chosen file cannot be read, a replacement is picked here -
        before any space is worked out - and written back to shared_data, so
        the e-ink pass draws the same one. Picking it later, as the fallback
        did, drew a full-height image into space already given to the info
        blocks, and the e-ink pass, asking again, could get none.
        """
        path = shared_data.get("meme_path")
        for attempt in range(2):
            if not path:
                return None
            try:
                image = self._open_image_robust(path)
                image.load()  # decode now: a broken file fails here, not mid-layout
                return image
            except Exception as e:
                print(f"⚠️ Could not read image {path}: {type(e).__name__}: {e}")
                if attempt:
                    return None
                path = self.pick_random_meme()
                shared_data["meme_path"] = path
        return None

    def _fitted_meme(self, shared_data, max_height):
        """The meme scaled to the layout with its corners rounded, or None.

        Decoding and LANCZOS scaling are the most expensive steps of a render.
        The web and e-ink passes lay out the same canvas, so the second pass
        takes the result of the first from shared_data.
        """
        cached = shared_data.get("fitted_meme")
        if cached and cached[0] == max_height:
            return cached[1]
        if not shared_data.get("meme_path"):
            return None
        try:
            meme = self._open_layout_meme(shared_data)
            if meme is None:
                raise ValueError("no readable image")
            aspect_ratio = meme.width / meme.height
            width = min(self.width - 40, int(max_height * aspect_ratio))
            height = int(width / aspect_ratio)
            if height > max_height:
                height = max_height
                width = int(height * aspect_ratio)
            meme = meme.resize((width, height), Image.Resampling.LANCZOS).convert("RGBA")
            meme = self.add_rounded_corners(meme, radius=20)
        except Exception as e:
            print(f"⚠️ Error loading meme for scaling: {e}")
            return None
        shared_data["fitted_meme"] = (max_height, meme)
        return meme

    def _paste_gradient_text(self, img, mask, xy, x_range, web_quality):
        """Color a text mask with the holiday gradient and paste it at xy.

        The gradient runs over absolute x positions, x_range being the start
        and span covered by the longest line, so that equal positions have the
        same color on every line.
        """
        start = self.get_color("holiday_start", web_quality)
        end = self.get_color("holiday_end", web_quality)
        x_min, span = x_range
        row = Image.new("RGB", (mask.width, 1))
        row.putdata([
            self.interpolate_color(start, end, max(0.0, min(1.0, (xy[0] + px - x_min) / span)))
            for px in range(mask.width)
        ])
        gradient = row.resize(mask.size, Image.Resampling.NEAREST)
        img.paste(gradient, xy, mask)

    def _draw_date(self, draw, date_text, y, web_quality):
        """Draw the date with its gradient. Returns the y position below it."""
        font = self._get_font(self.font_bold, self.get_optimal_date_font_size(date_text))
        start_color = self.get_color("hash_start", web_quality)
        end_color = self.get_color("hash_end", web_quality)
        bbox = font.getbbox(date_text)
        x = (self.width - (bbox[2] - bbox[0])) // 2
        for i, char in enumerate(date_text):
            color = self.interpolate_color(start_color, end_color, i / max(len(date_text) - 1, 1))
            draw.text((x, y), char, font=font, fill=color)
            char_bbox = font.getbbox(char)
            x += char_bbox[2] - char_bbox[0]
        return y + bbox[3] + 5

    def _draw_holiday_date(self, img, date_text, holiday_info, desc_font, desc_lines, y, web_quality):
        """Draw date and holiday title as one line.

        Returns the y position below it and the x range the gradient spans,
        which the description drawn underneath has to share.
        """
        title = holiday_info.get("title", "")
        text = f"{date_text}  {title}" if title else date_text
        # Allow a lower minimum than the plain date so long holiday titles
        # (e.g. "3. Januar 2009  Bitcoins Geburtstag") don't get clipped.
        font = self._get_font(self.font_bold, self.get_optimal_date_font_size(text, min_font_size=16))
        bbox = font.getbbox(text)
        text_width = bbox[2] - bbox[0]

        widths = [text_width]
        for line in desc_lines:
            line_bbox = desc_font.getbbox(line)
            widths.append(line_bbox[2] - line_bbox[0])
        x_min = min((self.width - w) // 2 for w in widths)
        x_max = max((self.width - w) // 2 + w for w in widths)
        x_range = (x_min, max(x_max - x_min, 1))

        mask = Image.new("L", (text_width, bbox[3] - bbox[1]), 0)
        ImageDraw.Draw(mask).text((-bbox[0], -bbox[1]), text, font=font, fill=255)
        self._paste_gradient_text(img, mask, ((self.width - text_width) // 2, y), x_range, web_quality)
        return y + bbox[3] + 5, x_range

    def _draw_holiday_description(self, img, holiday_info, desc_font, desc_lines, y, x_range, web_quality):
        """Draw the wrapped holiday description, centered, starting at y."""
        print(f"🎄 Rendering holiday: {holiday_info.get('title', 'No title')}")
        # Ascent+descent rather than the visual height, which would clip
        # descenders (g, p, q, y).
        ascent, descent = desc_font.getmetrics()
        line_height = ascent + descent + LINE_SPACING_MULTILINE
        mask = Image.new("L", (self.width, max(len(desc_lines) * line_height - LINE_SPACING_MULTILINE, 1)), 0)
        mask_draw = ImageDraw.Draw(mask)
        for i, line in enumerate(desc_lines):
            bbox = desc_font.getbbox(line)
            # Offset by -bbox[0] so the visual left edge lands on the centered x.
            x = (self.width - (bbox[2] - bbox[0])) // 2 - bbox[0]
            mask_draw.text((x, i * line_height), line, font=desc_font, fill=255)
        self._paste_gradient_text(img, mask, (0, y), x_range, web_quality)

    def _draw_info_blocks(self, draw, entries, y, gap, height_of, web_quality):
        """Draw info blocks downwards from y, with gap between them."""
        font_label = self._get_font(self.font_regular, FONT_SIZE_SMALL_LABEL)
        font_value = self._block_value_font()
        for entry in entries:
            block_fn, block_data = entry
            try:
                block_fn(draw, y, font_label, font_value, block_data, web_quality)
            except Exception as e:
                print(f"⚠️ Error rendering info block {block_fn.__name__}: {e}")
            y += height_of(entry) + gap

    def _block_value_font(self):
        return self._get_font(self.font_block_height, self._scale_font_size(124, min_value=52))

    def _choose_info_blocks(self, shared_data, space, height_of):
        """The info blocks for a meme-first layout, in display order.

        The choice is random unless one was made already, and is kept in
        shared_data so that both passes draw the same blocks.
        """
        info_blocks = shared_data["info_blocks"]
        if space <= 0 or not info_blocks:
            return []
        selected = shared_data.get("selected_info_blocks")
        if selected is not None:
            candidates = selected
        elif shared_data.get("preserve_layout", False):
            candidates = info_blocks
        else:
            candidates = random.sample(info_blocks, len(info_blocks))
        fitted = _fit_info_blocks(_move_donation_to_bottom(candidates), space, height_of)
        if selected is None:
            shared_data["selected_info_blocks"] = fitted
        return fitted

    def _render_image_with_shared_data(self, block_height, block_hash, mempool_api,
                                      shared_data, web_quality=False, skip_hash_frame=False):
        """
        Render image using pre-collected shared data to avoid duplicate API calls.

        Args:
            block_height (str): Current Bitcoin block height
            block_hash (str): Current Bitcoin block hash
            mempool_api (MempoolAPI, optional): Mempool API instance for formatting
            shared_data (dict): Pre-collected data (holiday, fee, meme, etc.)
            web_quality (bool): True for web display, False for e-ink
            skip_hash_frame (bool): If True, skip drawing the decorative hash border

        Returns:
            PIL.Image: Rendered dashboard image
        """
        holiday_info = shared_data["holiday_info"]
        font_block_label = self._get_font(self.font_regular, FONT_SIZE_SMALL_LABEL)
        font_block_value = self._block_value_font()

        img = Image.new('RGB', (self.width, self.height), color=self.get_color("background", web_quality))
        draw = ImageDraw.Draw(img)

        # --- Date, merged with the holiday title when a holiday is active ---
        date_text = self.get_localized_date(block_height)
        holiday_height = 0
        if holiday_info:
            desc_font, desc_lines = self._get_holiday_description_layout(holiday_info.get("description", ""))
            sample = desc_font.getbbox("Ay")
            holiday_height = (len(desc_lines) * (sample[3] - sample[1])
                              + (len(desc_lines) - 1) * LINE_SPACING_MULTILINE + HOLIDAY_PADDING)
            content_top_y, holiday_x_range = self._draw_holiday_date(
                img, date_text, holiday_info, desc_font, desc_lines, 20, web_quality)
        else:
            content_top_y = self._draw_date(draw, date_text, 20, web_quality)

        # Content may use the space down to where the hash frame visibly starts.
        # Must stay in sync with the y formula in _render_block_info_with_data.
        content_bottom_y = self.height - self.block_height_area + 3
        available_height = content_bottom_y - content_top_y

        # A little more separation when a holiday competes for attention.
        spacing = 12 if holiday_info else 10

        # Measuring a donation block wraps its message at several font sizes, so
        # each block is measured once per pass.
        heights = {}

        def height_of(entry):
            if id(entry) not in heights:
                heights[id(entry)] = self._get_info_block_height(*entry, font_block_label, font_block_value)
            return heights[id(entry)]

        def stacked_height(entries):
            return sum(map(height_of, entries)) + BLOCK_MARGIN * max(0, len(entries) - 1)

        # The description is pinned right below the date and is not part of the
        # even distribution of the other elements.
        y = content_top_y + 5
        if holiday_info:
            self._draw_holiday_description(img, holiday_info, desc_font, desc_lines, y, holiday_x_range, web_quality)
            y += holiday_height

        if self.config.get("prioritize_large_scaled_meme", False):
            # The meme gets all the space that the holiday and a guaranteed
            # donation leave it; other info blocks get what remains below it.
            reserved = 2 * spacing
            if holiday_info:
                reserved += holiday_height + 2 * spacing
            donation = next((e for e in shared_data["info_blocks"] if _is_guaranteed_donation_entry(e)), None)
            if donation:
                reserved += height_of(donation) + 2 * spacing
            max_meme_height = max(available_height - reserved, 0)
            meme_img = self._fitted_meme(shared_data, max_meme_height)
            meme_height = meme_img.height if meme_img else 0

            # Gaps around the meme and the blocks, and one more below a holiday.
            min_gaps = (4 if holiday_info else 3) * spacing
            info_blocks = self._choose_info_blocks(
                shared_data, available_height - meme_height - holiday_height - min_gaps, height_of)

            if info_blocks or holiday_info:
                num_gaps = 3 if info_blocks else 2
                free = content_bottom_y - y - meme_height - stacked_height(info_blocks)
                gap = max(spacing, free // num_gaps)
                y += gap
            else:
                gap = 0
                y = max(y, content_top_y + available_height // 2 - meme_height // 2)
            block_gap = BLOCK_MARGIN
            # Without an image, a fallback is drawn only into space nothing
            # else was given.
            fallback_height = 0 if info_blocks else max(50, max_meme_height)
        else:
            # All elements are always shown, with the free space distributed
            # evenly above, between and below them.
            info_blocks = shared_data["info_blocks"]
            blocks_height = stacked_height(info_blocks)
            num_gaps = len(info_blocks) + 2
            max_meme_height = max(
                50, available_height - blocks_height - num_gaps * spacing - holiday_height)
            meme_img = self._fitted_meme(shared_data, max_meme_height)
            fallback_height = max_meme_height
            meme_height = meme_img.height if meme_img else fallback_height

            gap = max(5, (available_height - blocks_height - meme_height - holiday_height) // num_gaps)
            y += gap
            block_gap = gap

        if meme_img:
            img.paste(meme_img, ((self.width - meme_img.width) // 2, y), meme_img)
            y += meme_img.height
        elif fallback_height:
            self._render_fallback_content(img, y, fallback_height, web_quality)
            y += fallback_height

        self._draw_info_blocks(draw, info_blocks, y + gap, block_gap, height_of, web_quality)

        # Block info at bottom
        self._render_block_info_with_data(img, draw, block_height, block_hash, font_block_label,
                                        font_block_value, mempool_api, shared_data["configured_fee"],
                                        shared_data["api_block_height"], web_quality,
                                        skip_hash_frame=skip_hash_frame,
                                        precached_fee=shared_data.get("precached_fee"))

        return img

    def _render_fallback_content(self, img, meme_top_y, available_height, web_quality):
        """
        Render fallback content (Twitter or meme) when pre-selected meme fails.
        """
        
        # Fallback to random meme selection
        print("🎲 Falling back to random meme selection")
        meme_path = self.pick_random_meme()
        if meme_path:
            try:
                # Render the fallback meme
                meme_img = self._open_image_robust(meme_path)
                
                # Calculate optimal size
                aspect_ratio = meme_img.width / meme_img.height
                target_width = min(self.width - 40, available_height * aspect_ratio)
                target_height = target_width / aspect_ratio
                
                if target_width != meme_img.width or target_height != meme_img.height:
                    meme_img = meme_img.resize((int(target_width), int(target_height)), Image.Resampling.LANCZOS)
                
                # Apply e-ink optimization if needed
                if not web_quality:
                    meme_img = self.convert_to_7color(meme_img, use_meme_optimization=True)
                    self.remove_graining_from_pil(meme_img)
                
                # Center and paste the meme
                x = (self.width - meme_img.width) // 2
                y = meme_top_y + (available_height - meme_img.height) // 2
                meme_img = meme_img.convert("RGBA")
                meme_img = self.add_rounded_corners(meme_img, radius=20)  
                img.paste(meme_img, (x, y), meme_img)
                
                print(f"⚙️ Rendered fallback meme: {meme_path}")
                
            except Exception as e:
                               print(f"⚠️ Error rendering fallback meme {meme_path}: {e}")
        else:
            print("⚠️ No fallback meme available")
