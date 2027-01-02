"""Text measurement and drawing: wrapping, truncation, squeezing to width
and the vertical-gradient draw used for headings.
"""

from PIL import Image
from PIL import ImageDraw


_JOINER = '\u200d'  # joins several emoji into one
_EMOJI_MODIFIERS = {'\ufe0f', _JOINER}


def _is_emoji(char):
    codepoint = ord(char)
    return (0x1F300 <= codepoint <= 0x1FFFF      # pictographs, emoticons, transport
            or 0x2600 <= codepoint <= 0x27BF     # symbols and dingbats
            or 0x1F1E0 <= codepoint <= 0x1F1FF   # regional indicators (flags)
            or 0x1F004 <= codepoint <= 0x1F0FF)  # mahjong and card symbols


class TextMixin:
    """Text measurement and drawing, mixed into the renderer."""

    @staticmethod
    def _has_emoji(text: str) -> bool:
        """Return True if *text* contains any Unicode emoji or symbol codepoints."""
        return any(_is_emoji(char) or char in _EMOJI_MODIFIERS for char in text)

    @staticmethod
    def _emoji_aware_getlength(text: str, font) -> float:
        """Measure text pixel width, approximating emoji characters as *font.size* wide.

        Roboto (and similar Latin fonts) have no emoji glyphs, so their own
        answer would be the width of the .notdef glyph.
        """
        if not TextMixin._has_emoji(text):
            return font.getlength(text)
        total = 0.0
        previous = ''
        for char in text:
            if _is_emoji(char):
                # One joined to the emoji before it is drawn as part of that one.
                total += 0 if previous == _JOINER else getattr(font, 'size', 20)
            elif char not in _EMOJI_MODIFIERS:
                total += font.getlength(char)
            previous = char
        return total

    @staticmethod
    def _wrap_text_to_lines(text: str, font, max_width: float, max_lines: int):
        """Word-wrap *text* into at most *max_lines* pixel-width-limited lines.

        Returns a list of lines where ALL words fit cleanly, or None if the text
        cannot be arranged without truncation (signalling the caller to reduce
        font size and retry).
        """
        _getlength = TextMixin._emoji_aware_getlength
        words = text.split()
        lines = []
        current = ""
        for word in words:
            if _getlength(word, font) > max_width:
                return None  # single word too wide — reduce font size
            candidate = (current + " " + word).strip()
            if _getlength(candidate, font) <= max_width:
                current = candidate
            else:
                if current:
                    lines.append(current)
                current = word
                if len(lines) >= max_lines:
                    return None  # would need more lines than allowed — reduce font size
        if current and len(lines) < max_lines:
            lines.append(current)
        return lines

    @staticmethod
    def _wrap_text_truncated(text: str, font, max_width: float, max_lines: int) -> list:
        """Fill up to *max_lines* with word-wrapped text, adding '…' at the last word
        boundary if not all words fit.  Used as a last-resort fallback at minimum
        font size when _wrap_text_to_lines cannot find a clean fit.
        """
        def fits(line):
            return TextMixin._emoji_aware_getlength(line, font) <= max_width

        words = text.split()
        lines = []
        current = []
        for word in words:
            # A single word that is too wide gets a line of its own all the same.
            if current and not fits(" ".join([*current, word])):
                lines.append(" ".join(current))
                current = []
                if len(lines) == max_lines:
                    break
            current.append(word)
        if current and len(lines) < max_lines:
            lines.append(" ".join(current))
        if not lines:
            return ["…"]
        if sum(len(line.split()) for line in lines) < len(words):
            last = lines[-1].split()
            while last and not fits(" ".join(last) + "…"):
                last.pop()
            lines[-1] = " ".join(last) + "…"
        return lines

    @staticmethod
    def _squeezed_glyphs(text, font, squeeze_char, squeeze):
        """
        Lay out a number with less space around its thousands separators.

        A separator keeps `squeeze` of its natural side bearing, equally on both
        sides and at least a pixel.

        Returns:
            ([(character, x to draw it at)], [(left, right) of each separator], width)
        """
        glyphs, separators = [], []
        x = 0.0
        for ch in text:
            advance = font.getlength(ch)
            if ch != squeeze_char:
                glyphs.append((ch, x))
                x += advance
                continue
            left, _, right, _ = font.getbbox(ch)
            glyph_width = right - left
            gap = max(1.0, max(0.5, (advance - glyph_width) / 2) * squeeze)
            glyphs.append((ch, x + gap - left))
            separators.append((x + gap, x + gap + glyph_width))
            x += glyph_width + 2 * gap
        return glyphs, separators, int(x)

    def draw_vertical_gradient_text(self, img, glyphs, width, x, y, font, start_color, end_color):
        """Draw text laid out by _squeezed_glyphs() with a top-to-bottom gradient."""
        ascent, descent = font.getmetrics()
        text_height = ascent + descent + 8  # extra pixels for safety
        text_img = Image.new("L", (width, text_height), 0)
        text_draw = ImageDraw.Draw(text_img)
        for ch, glyph_x in glyphs:
            text_draw.text((int(glyph_x), 0), ch, font=font, fill=255)

        # The gradient spans the ink, not the layout box. Digits fill only the
        # part from the cap top to the baseline, and would show neither end color.
        ink = text_img.getbbox()
        ink_top, ink_bottom = (ink[1], ink[3] - 1) if ink else (0, text_height - 1)
        ink_span = max(ink_bottom - ink_top, 1)

        gradient = Image.new("RGBA", (width, text_height))
        gradient_draw = ImageDraw.Draw(gradient)
        for row in range(text_height):
            t = min(1.0, max(0.0, (row - ink_top) / ink_span))
            color = tuple(int(start + (end - start) * t) for start, end in zip(start_color[:3], end_color[:3]))
            gradient_draw.line([(0, row), (width, row)], fill=(*color, 255))

        gradient.putalpha(text_img)
        img.paste(gradient, (int(x), int(y)), gradient)
