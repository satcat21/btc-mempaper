"""The block-hash frame around the meme and the block info drawn inside it.
"""

from PIL import Image
from PIL import ImageDraw

from utils.number_format import EU, group_mark

# How much of its natural width a thousands separator takes in the block height,
# so that the number fits comfortably inside the frame.
_SEPARATOR_WIDTH = 0.35

_FEE_LABELS = {"fastestFee": "fastest", "halfHourFee": "half_hour", "hourFee": "hour",
               "economyFee": "economy", "minimumFee": "minimum"}


class HashFrameMixin:
    """The block-hash frame around the meme and the block info drawn inside it."""

    def add_rounded_corners(self, img, radius):
        mask = Image.new('L', img.size, 0)
        draw = ImageDraw.Draw(mask)
        draw.rounded_rectangle([0, 0, img.size[0], img.size[1]], radius=radius, fill=255)
        img_rounded = img.copy()
        img_rounded.putalpha(mask)
        return img_rounded

    def interpolate_color(self, start, end, t):
        return tuple(int(start[i] + (end[i] - start[i]) * t) for i in range(3))

    def _frame_pairs(self):
        """How many character pairs wide and high the frame is."""
        return (24, 9) if self.width >= 1000 else (23, 10)

    def _frame_font(self):
        return self._get_font(self.font_mono, self._scale_font_size(11, min_value=8))

    def _pair_gap(self):
        """The space between two character pairs, in pixels."""
        gap = self._scale_px(6, min_value=2)
        if self.ui_scale > 1.0:
            gap += int(round((self.ui_scale - 1.0) * 2))
        return gap

    def _hash_pairs(self, block_hash, count, web_quality):
        """The first count pairs of the hash with their gradient colors, repeating it if short."""
        # The frame takes on the holiday gradient to match the holiday date.
        theme = "holiday" if self.get_today_btc_holiday() else "hash"
        start = self.get_color(f"{theme}_start", web_quality)
        end = self.get_color(f"{theme}_end", web_quality)
        text = (block_hash or "").strip()
        if len(text) < 2:
            text = "00" * max(32, count)
        pairs = []
        for i in range(count):
            first = (2 * i) % len(text)
            pairs.append((text[first] + text[(2 * i + 1) % len(text)],
                          self.interpolate_color(start, end, first / max(len(text) - 1, 1))))
        return pairs

    def draw_hash_frame(self, draw, y, block_hash, web_quality=True):
        """
        Draw a block hash as a centered rectangular frame with its top edge at y.

        The hash runs from the upper left corner both ways round: along the top
        and down the right side, and down the left side and along the bottom.
        """
        columns, rows = self._frame_pairs()
        pairs = self._hash_pairs(block_hash, columns + rows - 1, web_quality)
        font = self._frame_font()
        left, top, right, bottom = font.getbbox("0")
        pair_width = 2 * int(right - left)
        char_height = int(bottom - top)
        column_step = pair_width + self._pair_gap()
        # Wide screens get more room, so the fee text stays inside the frame.
        row_space = self._scale_px(11 if self.width >= 1000 else 8, min_value=3)
        row_step = char_height + row_space

        frame_width = columns * column_step - self._pair_gap()
        x = max(0, (self.width - frame_width) // 2)
        sides_y = y + row_step
        bottom_y = (sides_y + (rows - 3) * row_step + char_height
                    + max(1, row_space // 2) + self._scale_px(4, min_value=1))

        def draw_pairs(start, count, x, y, dx, dy):
            for i, (text, color) in enumerate(pairs[start:start + count]):
                draw.text((x + i * dx, y + i * dy), text, fill=color, font=font)

        draw_pairs(0, columns, x, y, column_step, 0)
        draw_pairs(1, rows - 2, x, sides_y, 0, row_step)
        draw_pairs(columns, rows - 2, x + frame_width - pair_width, sides_y, 0, row_step)
        draw_pairs(rows - 1, columns, x, bottom_y, column_step, 0)

    def _height_gradient(self, height, configured_fee, precached_fee, mempool_api, web_quality):
        """The (top, bottom) colors of the block height, from the fees around it.

        The gradient reads the configured tier against its usual level. The top
        is the fee of the previous block. The bottom is configured_fee, the very
        number printed under it, so that the two can never disagree.
        """
        fees = precached_fee if isinstance(precached_fee, dict) else None
        known = self.block_fee_cache.get(height, {}).get('fee_data')
        if not fees and mempool_api and not (known and self._block_fee_cache["current"]["height"] == height):
            fees = mempool_api.get_fee_recommendations()
        if fees:
            self._update_block_fee_cache(height, fees)

        cache = self._block_fee_cache
        tier = self.config.get("fee_parameter", "minimumFee")
        current = configured_fee
        if current is None:
            current = self._get_fee_for_parameter(cache["current"]["height"], tier)
        # Below the network's own minimum there is nothing cheaper to wait for.
        # It goes to zero on a cleared mempool, where no floor is right.
        floor = precached_fee.get("minimumFee") if isinstance(precached_fee, dict) else None
        if floor is None:
            floor = self._get_fee_for_parameter(cache["current"]["height"], "minimumFee")
        previous = self._get_fee_for_parameter(cache["previous"]["height"], tier)
        return self.fee_to_colors(current, previous, web_quality, floor)

    def _frame_text_width(self):
        """The width a text can have inside the frame, with a margin on both sides."""
        columns, _ = self._frame_pairs()
        left, _, right, _ = self._frame_font().getbbox("0")
        inner = (columns * 2 - 4) * (right - left) + (columns - 1) * self._pair_gap()
        return max(self._scale_px(200, min_value=80), inner - 2 * self._scale_px(8, min_value=3))

    def _fit_height_font(self, text, font, separator):
        """(font, text width) for the block height, scaled down if it is too wide."""
        width = self._squeezed_text_width(text, font, _SEPARATOR_WIDTH, separator)
        target = self._frame_text_width()
        if width <= target:
            return font, width
        size = max(self._scale_font_size(20, min_value=12),
                   int(self._scale_font_size(124, min_value=52) * target / width))
        font = self._get_font(self.font_block_height, size)
        return font, self._squeezed_text_width(text, font, _SEPARATOR_WIDTH, separator)

    def _render_block_info_with_data(self, img, draw, block_height, block_hash, font_block_value,
                                     mempool_api, shared_data, web_quality, skip_hash_frame=False):
        """
        Draw the block height, its fee label and the hash frame around them.

        Args:
            skip_hash_frame: Leave the frame out, when the hash is not known yet.
        """
        api_block_height = shared_data["api_block_height"]
        height = str(block_height if api_block_height is None else api_block_height)
        configured_fee = shared_data["configured_fee"]
        top_color, bottom_color = self._height_gradient(
            height, configured_fee, shared_data.get("precached_fee"), mempool_api, web_quality)

        # Grouped by the same setting as every other figure on the screen.
        try:
            text = self._format_number(int(height), 0)
        except ValueError:
            text = height
        separator = group_mark(getattr(self, 'number_format', EU))
        font, text_width = self._fit_height_font(text, font_block_value, separator)

        frame_y = self.height - self.block_height_area
        if not skip_hash_frame:
            self.draw_hash_frame(draw, frame_y + 3, block_hash, web_quality)

        # A number in a smaller font moves down by half the height it lost, so
        # it stays vertically centered in the frame.
        centering = max(0, (font_block_value.getmetrics()[0] - font.getmetrics()[0]) // 2)
        value_y = (frame_y + self._scale_px(24, min_value=8)
                   - self._scale_px(25, min_value=8) + centering)
        x = (self.width - text_width) // 2
        self.draw_vertical_gradient_text(img, draw, text, x, value_y + self._scale_px(10, min_value=3),
                                         font, top_color, bottom_color,
                                         dot_fraction=_SEPARATOR_WIDTH, squeeze_char=separator)
        if configured_fee is None:
            return

        # Measured on the digits alone: a comma descends far enough to push the
        # label onto the hash frame below it.
        digits = ''.join(c for c in text if c.isdigit()) or text
        _, top, _, bottom = font.getbbox(digits)
        fee_y = value_y + bottom - top + self._scale_px(42, min_value=14)
        spans = [] if separator != ',' else [
            (x + start, x + end) for start, end
            in self._squeezed_char_spans(text, font, _SEPARATOR_WIDTH, separator)]
        self._draw_fee_label(draw, configured_fee, fee_y, bottom_color, spans, x + text_width / 2.0)

    def _draw_fee_label(self, draw, fee, y, color, comma_spans, middle):
        """Draw the fee line, stepping around the commas that hang into it.

        With commas above, the label goes left and the value right of the one
        nearest the middle. Where that does not fit, the whole line is centered.
        """
        tier = self.config.get("fee_parameter", "minimumFee")
        label = f"{self.t.get(_FEE_LABELS.get(tier, 'minimum'), 'Unknown')}:"
        value = f"{self._format_fee(fee)} sat/vB"
        font = self._get_font(self.font_regular, self._scale_font_size(12, min_value=8))
        if comma_spans:
            gap = self._scale_px(10, min_value=4)
            margin = self._scale_px(6, min_value=2)
            split = min(comma_spans, key=lambda s: abs((s[0] + s[1]) / 2.0 - middle))
            label_x = split[0] - gap - font.getlength(label)
            value_x = split[1] + gap
            value_end = value_x + font.getlength(value)
            hits_comma = any(
                (value_x <= end and value_end >= start) or (label_x <= end and split[0] - gap >= start)
                for start, end in comma_spans if (start, end) != split)
            if label_x >= margin and value_end <= self.width - margin and not hits_comma:
                draw.text((int(label_x), y), label, font=font, fill=color)
                draw.text((int(value_x), y), value, font=font, fill=color)
                return
        self.draw_centered(draw, f"{label} {value}", y, font, color)

    def patch_hash_frame_on_image(self, img, block_hash, web_quality):
        """
        Add the hash frame to an image that was rendered with skip_hash_frame=True.

        Args:
            img: PIL Image to draw on (modified in-place)
            block_hash: The actual block hash string
            web_quality: True for web image, False for e-ink
        """
        self.draw_hash_frame(ImageDraw.Draw(img), self.height - self.block_height_area + 3,
                             block_hash, web_quality)
