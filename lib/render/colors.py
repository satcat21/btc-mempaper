"""Palette handling: theme color lookup and the e-paper quantisation that
maps a full-color render onto the panel's fixed ink set.
"""

from PIL import Image, ImageEnhance
from utils.color_lut import ColorLUT
from utils.epd_color_fix import WAVESHARE_EPD_COLORS, get_closest_epd_color

# Named colors whose ink is chosen by hand; any other gets the closest ink.
_NAMED_INKS = {
    'black': 'BLACK', 'white': 'WHITE',
    'red': 'RED', 'fire_brick': 'RED',
    'green': 'GREEN', 'forest_green': 'GREEN',
    'blue': 'BLUE', 'steel_blue': 'BLUE',
    'yellow': 'YELLOW', 'goldenrod': 'YELLOW',
    'orange': 'ORANGE', 'peru': 'ORANGE', 'chocolate': 'ORANGE',
}


# Black, white, green, blue, red, yellow and orange. The unused entries repeat
# black, so no other color can be picked.
_E_INK_PALETTE = [
    0, 0, 0,
    255, 255, 255,
    0, 255, 0,
    0, 0, 255,
    255, 0, 0,
    255, 255, 0,
    255, 128, 0,
] + [0, 0, 0] * (256 - 7)


class ColorMixin:
    """Theme color lookup and e-paper quantisation."""

    def get_color(self, color_name, web_quality=False):
        """
        RGB values for a theme key, a named color or an RGB list.

        Args:
            color_name (str or list): Theme key, named color or RGB list
            web_quality (bool): True for web display, False for e-ink

        Returns:
            tuple: RGB color tuple
        """
        if isinstance(color_name, list) and len(color_name) == 3:
            return tuple(color_name)
        if not isinstance(color_name, str):
            return (0, 0, 0)
        if color_name in self.color_sets["light"]:
            return self._theme_color(color_name, web_quality)
        if web_quality:
            return tuple(ColorLUT.get_color(color_name, "web"))
        ink = _NAMED_INKS.get(color_name.lower())
        if ink:
            return WAVESHARE_EPD_COLORS[ink]
        try:
            return get_closest_epd_color(tuple(ColorLUT.get_color(color_name, "eink")))
        except Exception:
            return WAVESHARE_EPD_COLORS['BLACK']

    def _theme_color(self, key, web_quality):
        dark = self.config.get("color_mode_dark" if web_quality else "eink_dark_mode", False)
        # Every surface behind e-ink is pure black or white. The panel has no
        # grey and dithers what it cannot print, so a dark grey card would come
        # out as speckle that bleeds into the text on it. The outline follows:
        # against a same-tone page it is never visible as a frame.
        if not web_quality and key in ("background", "info_bg", "info_outline"):
            return (0, 0, 0) if dark else (255, 255, 255)
        color = self.color_sets["dark" if dark else "light"].get(key, "#ffffff").lstrip("#")
        return tuple(int(color[i:i+2], 16) for i in (0, 2, 4))

    def convert_to_7color(self, img):
        """
        Convert an image to the e-paper palette, dithered for smooth gradients.

        Args:
            img (PIL.Image): Input image

        Returns:
            PIL.Image: RGB image using only the palette's colors
        """
        palette_img = Image.new("P", (1, 1))
        palette_img.putpalette(_E_INK_PALETTE)
        # The ink set is duller than a screen; a little contrast makes up for it.
        boosted = ImageEnhance.Contrast(img).enhance(1.2)
        return boosted.convert("RGB").quantize(
            palette=palette_img, dither=Image.FLOYDSTEINBERG).convert("RGB")
