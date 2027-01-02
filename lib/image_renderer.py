"""Drawing the dashboard, once for the browser and once for the e-ink panel.

render_dual_images() is the entry point. Both images share one layout; the
e-ink one uses the colors the panel can show, see ColorLUT.
"""

import contextlib
import functools
import hashlib
import os
import random
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from typing import NamedTuple
from PIL import Image, ImageDraw, ImageFont

from utils.webp_probe_cache import cached_probe

from lib.btc_holidays import btc_holidays
from utils.translations import translations_for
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
from lib.render.dual_images import DualImageMixin, enabled_info_blocks


def _probe_webp_decode() -> bool:
    """Whether Pillow can decode WebP here.

    On ARMv6 with a NEON-compiled libwebp that is a SIGILL, which cannot be
    caught, so the attempt is made in a subprocess.
    """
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


@functools.cache
def _load_pilmoji():
    """(Pilmoji, emoji source), or None without the optional pilmoji package.

    Loaded with the first text that contains an emoji: pilmoji pulls in large
    Unicode tables, about 4 s of import on a Pi Zero.
    """
    try:
        from pilmoji import Pilmoji
        from pilmoji.source import TwitterEmojiSource
    except ImportError:
        return None

    class CachedEmojiSource(TwitterEmojiSource):
        """Keeps every emoji image downloaded from Twitter's CDN on disk, so that
        it can be drawn offline the next time."""
        _CACHE_DIR = os.path.join("cache", "emoji_cache")

        def request(self, url: str) -> bytes:
            os.makedirs(self._CACHE_DIR, exist_ok=True)
            name = hashlib.md5(url.encode(), usedforsecurity=False).hexdigest() + ".png"
            cache_file = os.path.join(self._CACHE_DIR, name)
            if os.path.exists(cache_file):
                with open(cache_file, "rb") as fh:
                    return fh.read()
            data = super().request(url)
            with contextlib.suppress(OSError), open(cache_file, "wb") as fh:
                fh.write(data)
            return data

    return Pilmoji, CachedEmojiSource


COLOR_SETS = {
    "light": {
        "background": "#ffffff",
        "date_normal": "#222222",
        "date_holiday": "#b22222",
        "holiday_start": "#F7931A",
        "holiday_end": "#C62828",
        "btc_price": "#17805B",
        "moscow_time": "#17805B",
        "hashrate": "#B89C1D",
        "found_blocks": "#B89C1D",
        "info_header": "#222222",
        "info_value": "#222222",
        "info_unit": "#808080",
        "info_bg": "#ffffff",        # matches "background", as in dark mode
        "info_outline": "#E9ECEF",
        "hash_start": "#1c82c0",
        "hash_end": "#c040a8",
        "green": "#388E3C",
        "yellow": "#FFA000",
        "orange": "#F57C00",
        "red": "#C62828",
        "blue": "#1976D2",
        "black": "#343a40",
        "wallet_balance": "#1565C0", # darker blue for wallet balance
        "fiat_balance": "#1565C0",
        "donation": "#F7931A",
        "countdown": "#C55A00",
        "halving": "#1565C0",
        "network_hashrate": "#6A1B9A",
        "network_difficulty": "#6A1B9A",
        "difficulty_retarget": "#00796B",
        "difficulty_change": "#00796B",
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
        "green": "#81C784",
        "yellow": "#FFF566",
        "orange": "#FFB347",
        "red": "#FF6F6F",
        "blue": "#4FC3F7",
        "black": "#CCCCCC",
        "wallet_balance": "#09a3ba",
        "fiat_balance": "#09a3ba",
        "donation": "#F7931A",
        "countdown": "#FF9E40",
        "halving": "#4FC3F7",
        "network_hashrate": "#CE93D8",
        "network_difficulty": "#CE93D8", # same soft purple for difficulty
        "difficulty_retarget": "#4DB6AC",
        "difficulty_change": "#4DB6AC",
    }
}

# The canvas the layout is designed for. The dashboard is always rendered
# portrait; other panels scale from here.
BASE_CANVAS_WIDTH = 480
BASE_CANVAS_HEIGHT = 800

# Layout sizes on that canvas, each with the least it may scale down to.
_BASE_SIZES = {
    'info_block_height': (60, 32),
    'element_margin': (20, 8),
    'card_radius': (15, 6),
    'side_padding': (20, 8),
    'block_inner_margin': (10, 4),
    'label_padding_top': (5, 2),
    'label_to_value_spacing': (8, 3),
    'line_spacing': (10, 4),
    'line_spacing_multiline': (4, 2),
    'holiday_padding': (24, 10),
    'standard_spacing': (20, 8),
    'font_small_label': (14, 10),
    'font_large_value': (27, 16),
    'font_holiday_desc': (18, 12),
}


def _is_donation_entry(entry):
    return bool(entry and entry[0].__name__ == 'render_donation_block')


def _is_guaranteed_donation_entry(entry):
    if not _is_donation_entry(entry):
        return False
    donation = entry[1]
    return isinstance(donation, dict) and bool(donation.get('_guaranteed'))


def _move_donation_to_bottom(entries):
    """Keep the donation block last, so it reads as a footer rather than a stat."""
    return sorted(entries, key=_is_donation_entry)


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
    """Positions on a canvas of this width, with these sizes (see _BASE_SIZES)."""

    def __init__(self, width, sizes):
        self.width = width
        self.sizes = sizes
        self.block_margin = sizes.side_padding + sizes.block_inner_margin

    def get_column_center(self, num_columns, column_index):
        """Calculate center X position for a column in multi-column layout."""
        col_width = self.width // num_columns
        return col_width * column_index + (col_width // 2)

    def get_text_centered_x(self, bbox, column_center=None):
        """Calculate X position to center text based on bounding box."""
        text_width = bbox[2] - bbox[0]
        if column_center is not None:
            return column_center - (text_width // 2)
        return (self.width - text_width) // 2

    def get_info_block_x_range(self):
        """The left and right edge of the info blocks."""
        return self.block_margin, self.width - self.block_margin

    def get_column_max_text_width(self, num_columns, inner_padding=2):
        """Max pixel width for value text centered in one column of a num_columns layout.

        inner_padding keeps the text from touching the edge of the block.
        """
        col_half = self.width // num_columns // 2
        return max(0, 2 * (col_half - self.block_margin - inner_padding))

    def get_label_y(self, block_y):
        """Get Y position for labels in info blocks."""
        return block_y + self.sizes.label_padding_top

    def get_value_y(self, block_y, label_height):
        """Get Y position for values in info blocks."""
        return self.get_label_y(block_y) + label_height + self.sizes.label_to_value_spacing


_DONATION_TIME_FORMATS = {
    "de": ("HH:mm 'Uhr', dd.MM.yyyy", "de"),
    "es": ("dd/MM/yyyy HH:mm 'h'", "es"),
    "fr": ("dd/MM/yyyy HH:mm 'h'", "fr"),
    "it": ("dd/MM/yyyy HH:mm", "it"),
    "en": ("MM/dd/yyyy h:mm a", "en_US"),
}


class _Space(NamedTuple):
    """The part of the image between the date and the hash frame."""
    top: int
    height: int
    holiday_height: int  # its description, at the top
    spacing: int         # the least gap between two elements


class _Layout(NamedTuple):
    """Where the meme and the info blocks go."""
    meme: Image.Image | None
    info_blocks: list
    y: int                # top of the meme
    gap: int              # between the meme and the info blocks
    block_gap: int        # between two info blocks
    fallback_height: int  # of what is drawn when there is no meme


def _stacked_height(entries, height_of):
    return sum(map(height_of, entries)) + BLOCK_MARGIN * max(0, len(entries) - 1)


class ImageRenderer(ColorMixin, MemeMixin, HashFrameMixin, TextMixin,
                    FormattingMixin, DualImageMixin):
    def __init__(self, config, translations):
        self.config = config
        self.t = translations

        self.color_sets = self._configured_colors(config)
        self._donation_data = None  # the donation to show, set before each render
        self.block_fee_cache = {}  # {block_height: {'fee_data': ...}}
        self.fee_param = config.get('fee_param', 'fastestFee')
        self.fee_baseline = self._load_fee_baseline()
        self.lang = config.get("language", "en")
        # Punctuation for every figure drawn. Deliberately its own setting and
        # not a consequence of self.lang - see utils/number_format.
        self.number_format = normalize_style(config.get("number_format", EU))

        # Always the landscape-native dimensions of the panel.
        if "display_width" in config and "display_height" in config:
            self.display_width, self.display_height = config["display_width"], config["display_height"]
        else:
            self.display_width, self.display_height = DEVICE_DIMENSIONS.get(
                config.get("omni_device_name", ""), (1600, 1200))
        self.block_height_area_base = config.get("block_height_area", 180)
        self.e_ink_enabled = config.get("e-ink-display-connected", True)
        self._apply_layout_settings()

        self.meme_dir = os.path.join("static", "memes")
        self.opsec_dir = os.path.join("static", "opsec")

        # What is known about the meme folder, as scanning its thousands of files
        # takes long.
        self._meme_cache_files = []          # sorted list of image filenames
        self._meme_cache_stems = set()       # filename stems (no extension) for quick lookup
        self._meme_cache_meta = {}           # stem -> list of searchable strings
        self._meme_cache_tags = {}           # stem -> list of tag strings (for display/editing)
        self._meme_cache_api_tags = {}       # stem -> list of API-sourced tags (read-only)
        self._meme_cache_stem_to_file = {}   # stem -> actual filename on disk
        self._meme_cache_ts = 0.0            # last rebuild timestamp
        self._meme_cache_dir_mtime = None    # meme folder mtime at last rebuild

        self._recent_memes = []              # the last paths shown, to avoid repeats
        self._holiday_rr_index = {}          # round-robin index per date key (MM-DD)
        # Sampling *without* replacement: every meme is shown once before any is
        # shown twice. Plain random.choice over 4800 memes still repeats ~3x a day
        # (birthday paradox) and only reaches ~60% of the library in a month.
        # Holds filenames already used in the current cycle; cleared when exhausted.
        self._meme_cycle_seen = set()
        self._holiday_cycle_seen = {}        # keyword-signature -> set of used stems

        self.font_regular = os.path.join("static", "fonts", "Roboto-Regular.ttf")
        self.font_bold = os.path.join("static", "fonts", "Roboto-Bold.ttf")
        self.font_mono = os.path.join("static", "fonts", "IBMPlexMono-Bold.ttf")
        self.font_block_height = os.path.join("static", "fonts", "RobotoCondensed-ExtraBold.ttf")
        self._font_cache = {}  # (path, size) -> font

        self.btc_price_api = BitcoinPriceAPI(config)
        self.bitaxe_api = BitaxeAPI(config)
        self.wallet_api = WalletBalanceAPI(config)
        # Every price on the image comes from one client, so that one cached
        # response answers the price block and the wallet's fiat value alike.
        self.wallet_api.price_api = self.btc_price_api

    @staticmethod
    def _configured_colors(config):
        """The color sets with the colors of the settings in place."""
        color_sets = {mode: colors.copy() for mode, colors in COLOR_SETS.items()}
        for mode, colors in color_sets.items():
            for setting, names in COLOR_OVERRIDES.items():
                color = config.get(f"{setting}_{mode}")
                if color is not None:
                    colors.update(dict.fromkeys(names, color))
        return color_sets

    @staticmethod
    def _load_fee_baseline():
        """What each fee tier has normally cost lately, which tells the relative
        color scales whether the current fee is cheap or dear.

        Shared process-wide: this renderer is rebuilt on every config change, and
        the window is measured in weeks. None leaves fee_to_colors on the
        absolute scale.
        """
        try:
            from managers.fee_tier_baseline import get_shared_tier_baseline
            return get_shared_tier_baseline(
                cache_path=os.path.join("cache", "fee_tier_history.json"),
                day_path=os.path.join("cache", "fee_tier_today.json"),
            )
        except Exception as e:
            print(f"⚠️ Fee baseline unavailable: {e}")
            return None

    def _open_image_robust(self, path: str) -> 'Image.Image':
        """Open an image file, falling back to ImageMagick when PIL lacks codec support.

        On ARMv6 (Pi Zero 1WH), PIL's WebP decode dies with SIGILL, which no
        except clause can catch. There such a file goes straight to ImageMagick,
        whose subprocess can die without taking the app along.

        Raises if all attempts fail.
        """
        ext = os.path.splitext(path)[1].lower()
        if ext not in ('.webp', '.avif', '.heic', '.heif'):
            return Image.open(path)
        pil_error = None
        if _WEBP_PIL_DECODE_SAFE:
            try:
                return Image.open(path)
            except Exception as e:
                pil_error = e
        if self._has_imagemagick:
            return self._open_with_imagemagick(path, pil_error)
        raise pil_error or RuntimeError(
            f"PIL skipped for {ext} on ARMv6 and ImageMagick is not available — "
            f"install imagemagick: sudo apt-get install imagemagick")

    @functools.cached_property
    def _has_imagemagick(self):
        try:
            return subprocess.run(['convert', '--version'], capture_output=True, timeout=5).returncode == 0
        except Exception:
            return False

    @staticmethod
    def _open_with_imagemagick(path, pil_error):
        handle, png_path = tempfile.mkstemp(suffix='.png')
        os.close(handle)
        try:
            result = subprocess.run(['convert', path, png_path], capture_output=True, timeout=30)
            if result.returncode != 0:
                raise RuntimeError(f"ImageMagick convert failed: {result.stderr.decode(errors='replace')}")
            img = Image.open(png_path)
            img.load()  # force full decode before temp file is removed
            print(f"⚙️ Loaded via ImageMagick fallback: {os.path.basename(path)}")
            return img
        except Exception as e:
            reason = f"PIL error: {pil_error}" if pil_error else "PIL skipped (ARMv6)"
            raise RuntimeError(f"{reason}; ImageMagick fallback error: {e}") from e
        finally:
            with contextlib.suppress(OSError):
                os.unlink(png_path)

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

    def _draw_text_with_emoji(self, draw, xy, text, font, fill):
        """Draw text with color emoji, or plainly if it has none or pilmoji is missing."""
        loaded = _load_pilmoji() if self._has_emoji(text) else None
        if loaded:
            pilmoji_class, source = loaded
            try:
                with pilmoji_class(draw._image, source=source) as pilmoji:
                    pilmoji.text(xy, text, fill=fill, font=font)
                return
            except Exception as e:
                print(f"⚠️ Could not draw the emoji: {e}")
        draw.text(xy, text, font=font, fill=fill)

    def _get_resolution_scale(self):
        """The scale factor relative to the baseline canvas, keeping proportions."""
        return max(0.75, min(3.0, self.width / BASE_CANVAS_WIDTH, self.height / BASE_CANVAS_HEIGHT))

    def _scale_px(self, value, min_value=1):
        """Scale a pixel value using the current UI scale."""
        return max(min_value, int(round(value * self.ui_scale)))

    def _scale_font_size(self, value, min_value=8):
        """Scale font size using the current UI scale."""
        return self._scale_px(value, min_value)

    def _apply_layout_settings(self):
        """
        Apply width/height/layout settings for the portrait canvas.

        display_width/display_height hold the panel's landscape-native
        dimensions, so they are swapped here: a 800x480 panel renders 480x800.
        """
        self.width, self.height = self.display_height, self.display_width
        self.ui_scale = self._get_resolution_scale()
        self.block_height_area = self._scale_px(self.block_height_area_base, min_value=100)
        self.sizes = SimpleNamespace(**{name: self._scale_px(size, min_value=smallest)
                                        for name, (size, smallest) in _BASE_SIZES.items()})
        self.layout = LayoutCalculator(self.width, self.sizes)

    @staticmethod
    def _height_order(height):
        """Sort key for the fee cache. Its keys are strings, which would put
        '1000000' before '999999'. Anything that is no number comes first."""
        try:
            return (1, int(height))
        except (TypeError, ValueError):
            return (0, 0)

    @property
    def _block_fee_cache(self):
        """The newest block in the fee cache as 'current', the one before as 'previous'."""
        heights = sorted(self.block_fee_cache, key=self._height_order)[-2:] or [None]
        entries = [{'height': h, 'fee_data': self.block_fee_cache.get(h, {}).get('fee_data', {})}
                   for h in heights]
        return {'previous': entries[0], 'current': entries[-1]}

    def _get_fee_for_parameter(self, block_height, fee_param=None):
        """The fee of a tier as last read for a block height, or None."""
        fee_data = self.block_fee_cache.get(block_height, {}).get('fee_data') or {}
        return fee_data.get(fee_param or self.fee_param)

    def _update_block_fee_cache(self, block_height, fee_data):
        """
        Record the latest fee reading against the block height it was taken at.

        Fees move within a block and the label under the height follows them,
        so the entry for the height on screen is rewritten with every reading.
        Once the next block lands it stays as it was last shown, and becomes
        the top of the gradient.
        """
        self.block_fee_cache[block_height] = {'fee_data': fee_data}
        # Two heights are all the gradient needs; drop anything older.
        if len(self.block_fee_cache) > 2:
            del self.block_fee_cache[min(self.block_fee_cache, key=self._height_order)]

    def _draw_card(self, draw, y, height, web_quality):
        """The frame of an info block."""
        left, right = self.layout.get_info_block_x_range()
        draw.rounded_rectangle(
            [(left, y), (right, y + height)],
            radius=self.sizes.card_radius,
            fill=self.get_color("info_bg", web_quality),
            outline=self.get_color("info_outline", web_quality),
            width=4
        )

    def _render_stat_block(self, draw, block_y, columns, web_quality):
        """Draw one info card: a header above a value, in one or two columns.

        columns: a (header, value, color name) tuple per column. All values
        share the largest font size at which each of them fits its column.
        Returns the y position below the card.
        """
        self._draw_card(draw, block_y, self.sizes.info_block_height, web_quality)

        font_header = self._get_font(self.font_regular, self.sizes.font_small_label)
        font_value = self._shrink_font_to_fit(
            self.font_bold, [value for _, value, _ in columns],
            self.layout.get_column_max_text_width(len(columns)), self.sizes.font_large_value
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

        return block_y + self.sizes.info_block_height + self.sizes.element_margin

    def render_btc_price_block(self, draw, info_block_y, price_data, web_quality=False):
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

    def render_bitaxe_block(self, draw, info_block_y, bitaxe_data, web_quality=False):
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

        Independent of the display language.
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

    def render_countdown_block(self, draw, info_block_y, countdown_data, web_quality=False):
        """Render BTC supply countdown block: remaining BTC (left) and % mined (right)."""
        if countdown_data is None or countdown_data.get("error"):
            return info_block_y

        remaining_text = f"{self._format_number(countdown_data.get('remaining_btc', 0), 2)} BTC"
        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("btc_remaining", "BTC Remaining"), remaining_text, "countdown"),
            (self.t.get("pct_mined", "% Mined"),
             self._format_pct_mined(countdown_data.get("pct_mined", 0)), "countdown"),
        ], web_quality)

    def render_halving_block(self, draw, info_block_y, halving_data, web_quality=False):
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

    def render_network_block(self, draw, info_block_y, network_data, web_quality=False):
        """Render global network hashrate (left) and current difficulty (right)."""
        if network_data is None or network_data.get("error"):
            return info_block_y

        return self._render_stat_block(draw, info_block_y, [
            (self.t.get("network_hashrate", "Network Hashrate"),
             self._format_hashrate(network_data.get("currentHashrate", 0)), "network_hashrate"),
            (self.t.get("network_difficulty", "Difficulty"),
             self._format_difficulty(network_data.get("currentDifficulty", 0)), "network_difficulty"),
        ], web_quality)

    def render_difficulty_block(self, draw, info_block_y, network_data, web_quality=False):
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

    def _build_donation_header_text(self, amount_sats: int, timestamp: str, mode: str | None = None) -> str:
        """Build localized donation header text used for measure + render passes."""
        mode = mode if mode is not None else self.config.get("donation_display_mode", "latest")
        if mode == "auto":
            mode = (self._donation_data or {}).get("_effective_mode")
        lang = self.config.get("language", "en")
        t = translations_for(lang)
        if mode == "highest":
            title = t.get("donation_mode_highest", "Largest donation")
        else:
            title = t.get("donation_mode_latest", "Latest donation")
        unit = "Sat" if amount_sats == 1 else "Sats"
        return (f"{title}: {self._format_number(amount_sats, 0)} {unit} "
                f"({self._donation_time(timestamp, lang)})")

    @staticmethod
    def _donation_time(timestamp, lang):
        """A donation's ISO timestamp in local time, spelled the way the language does."""
        if not timestamp:
            return "—"
        try:
            from babel.dates import format_datetime
            moment = datetime.fromisoformat(timestamp)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            pattern, locale = _DONATION_TIME_FORMATS.get(lang, ("dd.MM.yyyy HH:mm", lang))
            return format_datetime(moment.astimezone(), pattern, locale=locale)
        except Exception:
            return timestamp.replace("T", " ")[:16]

    def _measure_donation_block_layout(self, donation_data):
        """Measure donation block geometry and choose largest 2-line body font that fits width."""
        left = self.sizes.side_padding + self.sizes.block_inner_margin + 2
        right = self.width - self.sizes.side_padding - self.sizes.block_inner_margin - 2
        content_width = max(20, right - left - self._scale_px(12, min_value=4))

        header_text = self._build_donation_header_text(
            donation_data.get("amount_sats", 0), donation_data.get("timestamp", ""))
        header_font = self._fitting_header_font(header_text, content_width)
        header_bbox = header_font.getbbox(header_text)
        header_h = header_bbox[3] - header_bbox[1]
        header_top_offset = self.layout.get_label_y(0)

        message = (donation_data.get("message") or "").strip() or "—"
        content_font, lines = self._fit_donation_message(message, content_width)
        line_bbox = content_font.getbbox("Ag")
        line_h = line_bbox[3] - line_bbox[1]
        line_gap = self._scale_px(3, min_value=1)
        body_h = len(lines) * line_h + (len(lines) - 1) * line_gap
        body_top_gap = self._scale_px(4, min_value=2)
        bottom_pad = self._scale_px(6, min_value=2)

        return {
            "content_center_x": (left + right) // 2,
            "header_text": header_text,
            "header_font": header_font,
            "header_h": header_h,
            "header_top_offset": header_top_offset,
            "line_gap": line_gap,
            "content_font": content_font,
            "lines": lines,
            "line_h": line_h,
            "body_top_gap": body_top_gap,
            "block_height": max(self.sizes.info_block_height,
                                header_top_offset + header_h + body_top_gap + body_h + bottom_pad),
        }

    def _fitting_header_font(self, text, width):
        """The largest label font the text fits the width in, the normal one if none does."""
        for size in range(self.sizes.font_small_label, self._scale_font_size(8, min_value=8), -1):
            font = self._get_font(self.font_regular, size)
            if font.getlength(text) <= width:
                return font
        return self._get_font(self.font_regular, self.sizes.font_small_label)

    def _fit_donation_message(self, message, width, max_lines=2):
        """(font, lines) for the message: the largest size that fits.

        One line may be as large as the values of the other info blocks, which
        keeps the block as high as they are. More lines get a smaller limit.
        """
        min_size = self._scale_font_size(8, min_value=8)
        max_size = max(min_size, self._scale_font_size(self.sizes.font_large_value, min_value=12))
        multiline_size = max(min_size, self._scale_font_size(27, min_value=12))
        for size in range(max_size, min_size - 1, -1):
            font = self._get_font(self.font_bold, size)
            lines = self._wrap_text_to_lines(message, font, width, max_lines)
            if lines:
                break
        else:
            font = self._get_font(self.font_bold, min_size)
            return font, self._wrap_text_truncated(message, font, width, max_lines)
        if len(lines) == 1 or size <= multiline_size:
            return font, lines
        font = self._get_font(self.font_bold, multiline_size)
        return font, (self._wrap_text_to_lines(message, font, width, max_lines)
                      or self._wrap_text_truncated(message, font, width, max_lines))

    def _get_info_block_height(self, block_fn, block_data):
        """Return dynamic height for variable-size blocks, defaulting to self.sizes.info_block_height."""
        if block_fn == self.render_donation_block and block_data:
            return self._measure_donation_block_layout(block_data)["block_height"]
        return self.sizes.info_block_height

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
        min_gaps = 2 * self.sizes.standard_spacing  # top + bottom gap around meme
        max_meme_h = max(0, available - min_gaps)

        aspect = meme_w / meme_h
        max_w = self.width - 40
        scaled_w = min(max_w, int(max_meme_h * aspect))
        scaled_h = int(scaled_w / aspect)
        scaled_h = min(scaled_h, max_meme_h)

        # 3 gaps: above meme, meme→blocks, blocks→hash frame
        space_for_blocks = (available - scaled_h) - 3 * self.sizes.standard_spacing
        if space_for_blocks <= 0:
            return 0

        # Approximate block unit: self.sizes.info_block_height + ~10 px margin between blocks
        block_unit = self.sizes.info_block_height + 10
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
        if not self.config.get("prioritize_large_scaled_meme", False):
            return None

        types = enabled_info_blocks(self.config)
        donation = self._donation_data if self.config.get("show_donation_block", False) else None
        # A guaranteed donation is shown even if the meme fills the screen; any
        # other one competes with the remaining blocks.
        guaranteed = isinstance(donation, dict) and bool(donation.get('_guaranteed'))
        if donation and not guaranteed:
            types.append('donation')

        limit = self._estimate_max_info_blocks(meme_path, block_height)
        random.shuffle(types)
        selected = types if limit < 0 else types[:limit]
        if guaranteed or 'donation' in selected:
            selected = [t for t in selected if t != 'donation'] + ['donation']
        return selected

    def render_donation_block(self, draw, info_block_y, donation_data, web_quality=False):
        """Render a Lightning donation info block with adaptive 2-line body and dynamic height."""
        if not donation_data:
            return info_block_y

        layout = self._measure_donation_block_layout(donation_data)
        block_height = layout["block_height"]

        self._draw_card(draw, info_block_y, block_height, web_quality)

        text_y = info_block_y + layout["header_top_offset"]
        header_bbox = layout["header_font"].getbbox(layout["header_text"])
        header_x = self.layout.get_text_centered_x(header_bbox, layout["content_center_x"])
        draw.text((header_x, text_y), layout["header_text"], font=layout["header_font"], fill=self.get_color("info_header", web_quality))

        start_y = text_y + layout["header_h"] + layout["body_top_gap"]
        for i, line in enumerate(layout["lines"]):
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

        return info_block_y + block_height + self.sizes.element_margin

    def render_wallet_balances_block(self, draw, info_block_y, balance_data, web_quality=False):
        """Render the watched balance, with its fiat value beside it when shown."""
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
            font_desc = self._get_font(self.font_regular, self.sizes.font_holiday_desc)
            return font_desc, [""]

        max_lines = 2
        inner_pad = max(self._scale_px(12, min_value=6), self.sizes.holiday_padding // 2)
        max_text_width = max(120, self.width - (2 * (self.sizes.side_padding + self.sizes.block_inner_margin + inner_pad)))

        base_size = self.sizes.font_holiday_desc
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
        """Today's Bitcoin holiday in the configured language, or None.

        Dates with several take turns.
        """
        today_key = datetime.now().strftime("%m-%d")
        holidays = btc_holidays.get(today_key)
        if not holidays:
            return None
        turn = self._holiday_rr_index.get(today_key, 0)
        self._holiday_rr_index[today_key] = turn + 1
        holiday = holidays[turn % len(holidays)]
        return holiday.get(self.lang) or holiday.get("en")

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
            print("⚠️ Failed to get complete fee and block info")
        except Exception as e:
            print(f"⚠️ Error getting fee info: {e}")
        return None, None

    def draw_centered(self, draw, text, y, font, fill="black"):
        """Draw text centered horizontally. Returns the y position for the next element."""
        bbox = font.getbbox(text)
        text_height = bbox[3] - bbox[1]
        x = self.layout.get_text_centered_x(bbox)
        draw.text((x, y), text, font=font, fill=fill)
        return y + text_height + self.sizes.line_spacing

    def _open_layout_meme(self, shared_data, max_height):
        """The image scaled for this layout, or None if neither it nor a replacement can be read.

        A replacement is written back to shared_data, so that the e-ink pass
        draws the same one.
        """
        for replaced in (False, True):
            path = shared_data.get("meme_path")
            if not path:
                break
            try:
                return self._load_scaled(path, max_height)
            except Exception as e:
                print(f"⚠️ Could not read image {path}: {type(e).__name__}: {e}")
            if not replaced:
                shared_data["meme_path"] = self.pick_random_meme()
        return None

    def _load_scaled(self, path, max_height):
        """An image at the size it has on the canvas: as wide as the margins
        allow, unless that is too high."""
        with self._open_image_robust(path) as image:
            aspect_ratio = image.width / image.height
            width = min(self.width - 40, int(max_height * aspect_ratio))
            height = int(width / aspect_ratio)
            if height > max_height:
                height = max_height
                width = int(height * aspect_ratio)
            # Lets the decoder shrink a large JPEG while reading it, which saves
            # most of the time and memory of a photo. Twice the size needed
            # leaves LANCZOS enough to work with.
            image.draft(None, (width * 2, height * 2))
            return image.resize((width, height), Image.Resampling.LANCZOS)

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
            meme = self._open_layout_meme(shared_data, max_height)
            if meme is None:
                raise ValueError("no readable image")
            meme = self.add_rounded_corners(meme.convert("RGBA"), radius=20)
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
        line_height = ascent + descent + self.sizes.line_spacing_multiline
        mask = Image.new("L", (self.width, max(len(desc_lines) * line_height - self.sizes.line_spacing_multiline, 1)), 0)
        mask_draw = ImageDraw.Draw(mask)
        for i, line in enumerate(desc_lines):
            bbox = desc_font.getbbox(line)
            # Offset by -bbox[0] so the visual left edge lands on the centered x.
            x = (self.width - (bbox[2] - bbox[0])) // 2 - bbox[0]
            mask_draw.text((x, i * line_height), line, font=desc_font, fill=255)
        self._paste_gradient_text(img, mask, (0, y), x_range, web_quality)

    def _draw_info_blocks(self, draw, entries, y, gap, height_of, web_quality):
        """Draw info blocks downwards from y, with gap between them."""
        for entry in entries:
            block_fn, block_data = entry
            try:
                block_fn(draw, y, block_data, web_quality)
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
        Draw the dashboard from data that has been collected already.

        Args:
            mempool_api: For the fee colors
            shared_data (dict): What the web and the e-ink image have in common,
                see render_dual_images
            web_quality (bool): True for web display, False for e-ink
            skip_hash_frame (bool): If True, skip drawing the decorative hash border

        Returns:
            PIL.Image: Rendered dashboard image
        """
        holiday_info = shared_data["holiday_info"]
        img = Image.new('RGB', (self.width, self.height), color=self.get_color("background", web_quality))
        draw = ImageDraw.Draw(img)

        # The date, merged with the holiday title when a holiday is active, and
        # the holiday's description pinned right below.
        date_text = self.get_localized_date(block_height)
        holiday_height = 0
        if holiday_info:
            desc_font, desc_lines = self._get_holiday_description_layout(holiday_info.get("description", ""))
            sample = desc_font.getbbox("Ay")
            holiday_height = (len(desc_lines) * (sample[3] - sample[1])
                              + (len(desc_lines) - 1) * self.sizes.line_spacing_multiline + self.sizes.holiday_padding)
            top, holiday_x_range = self._draw_holiday_date(
                img, date_text, holiday_info, desc_font, desc_lines, 20, web_quality)
            self._draw_holiday_description(img, holiday_info, desc_font, desc_lines, top + 5,
                                           holiday_x_range, web_quality)
        else:
            top = self._draw_date(draw, date_text, 20, web_quality)

        # Measuring a donation block wraps its message at several font sizes, so
        # each block is measured once per pass.
        heights = {}

        def height_of(entry):
            if id(entry) not in heights:
                heights[id(entry)] = self._get_info_block_height(*entry)
            return heights[id(entry)]

        space = _Space(
            top=top,
            # Content may use the space down to where the hash frame visibly
            # starts. Must stay in sync with _render_block_info_with_data.
            height=self.height - self.block_height_area + 3 - top,
            holiday_height=holiday_height,
            # A little more separation when a holiday competes for attention.
            spacing=12 if holiday_info else 10)
        arrange = (self._arrange_meme_first if self.config.get("prioritize_large_scaled_meme", False)
                   else self._arrange_evenly)
        layout = arrange(shared_data, space, height_of)

        y = layout.y
        if layout.meme:
            img.paste(layout.meme, ((self.width - layout.meme.width) // 2, y), layout.meme)
            y += layout.meme.height
        elif layout.fallback_height:
            self._render_fallback_content(img, y, layout.fallback_height, web_quality)
            y += layout.fallback_height
        self._draw_info_blocks(draw, layout.info_blocks, y + layout.gap, layout.block_gap, height_of, web_quality)

        self._render_block_info_with_data(img, draw, block_height, block_hash, self._block_value_font(),
                                          mempool_api, shared_data, web_quality, skip_hash_frame)
        return img

    def _arrange_meme_first(self, shared_data, space, height_of):
        """Give the meme all the space that the holiday and a guaranteed donation
        leave it; other info blocks get what remains below it."""
        spacing, holiday = space.spacing, space.holiday_height
        reserved = 2 * spacing
        if holiday:
            reserved += holiday + 2 * spacing
        donation = next(filter(_is_guaranteed_donation_entry, shared_data["info_blocks"]), None)
        if donation:
            reserved += height_of(donation) + 2 * spacing
        max_meme_height = max(space.height - reserved, 0)
        meme = self._fitted_meme(shared_data, max_meme_height)
        meme_height = meme.height if meme else 0

        # Gaps around the meme and the blocks, and one more below a holiday.
        min_gaps = (4 if holiday else 3) * spacing
        info_blocks = self._choose_info_blocks(
            shared_data, space.height - meme_height - holiday - min_gaps, height_of)

        y = space.top + 5 + holiday
        gap = 0
        if info_blocks or holiday:
            free = space.top + space.height - y - meme_height - _stacked_height(info_blocks, height_of)
            gap = max(spacing, free // (3 if info_blocks else 2))
            y += gap
        else:
            y = max(y, space.top + space.height // 2 - meme_height // 2)
        # Without an image, a fallback is drawn only into space nothing else was
        # given.
        return _Layout(meme, info_blocks, y, gap, BLOCK_MARGIN,
                       fallback_height=0 if info_blocks else max(50, max_meme_height))

    def _arrange_evenly(self, shared_data, space, height_of):
        """Show every element, with the free space distributed evenly above,
        between and below them."""
        info_blocks = shared_data["info_blocks"]
        taken = _stacked_height(info_blocks, height_of) + space.holiday_height
        gaps = len(info_blocks) + 2
        max_meme_height = max(50, space.height - taken - gaps * space.spacing)
        meme = self._fitted_meme(shared_data, max_meme_height)
        meme_height = meme.height if meme else max_meme_height
        gap = max(5, (space.height - taken - meme_height) // gaps)
        return _Layout(meme, info_blocks, space.top + 5 + space.holiday_height + gap, gap, gap,
                       fallback_height=max_meme_height)

    def _render_fallback_content(self, img, top_y, available_height, web_quality):
        """Draw a random meme where the chosen one could not be opened."""
        print("🎲 Falling back to random meme selection")
        path = self.pick_random_meme()
        if not path:
            print("⚠️ No fallback meme available")
            return
        try:
            meme = self._open_image_robust(path)
            scale = min((self.width - 40) / meme.width, available_height / meme.height)
            size = (int(meme.width * scale), int(meme.height * scale))
            if size != meme.size:
                meme = meme.resize(size, Image.Resampling.LANCZOS)
            if not web_quality:
                meme = self.convert_to_7color(meme)
            meme = self.add_rounded_corners(meme.convert("RGBA"), radius=20)
            img.paste(meme, ((self.width - meme.width) // 2,
                             top_y + (available_height - meme.height) // 2), meme)
            print(f"⚙️ Rendered fallback meme: {path}")
        except Exception as e:
            print(f"⚠️ Error rendering fallback meme {path}: {e}")
