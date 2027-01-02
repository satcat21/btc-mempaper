"""The screens the e-ink display shows while the device is being set up:

  - hotspot        : two QR codes, to join the Wi-Fi and to open the setup portal
  - hotspot overlay: the same two stamped onto the delivery image, in place of
                     its block height
  - connected      : one QR code for the dashboard, shown for a minute
  - notice         : plain text, for when something failed

All of them are light, whatever the dashboard's theme. They are read with a
phone in hand, and on e-ink black on white is both the sharpest the panel gets
and what QR scanners expect. delivery_state.py renders its image light as well.
"""

import os

import qrcode
from PIL import Image, ImageDraw, ImageFont

_STATIC_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'static'))
_CACHE_DIR = 'cache'

_BACKGROUND = (255, 255, 255)
_TEXT = (30, 30, 30)
_MUTED = (100, 100, 100)
_ORANGE = (247, 147, 26)
_GREEN = (56, 161, 105)
_CARD = (240, 240, 248)
_QR_INK = (20, 20, 20)

_BRAND_FONT = 'RobotoCondensed-Bold.ttf'
_BOLD_FONT = 'Roboto-Bold.ttf'
_REGULAR_FONT = 'Roboto-Regular.ttf'
_MONO_FONT = 'IBMPlexMono-Medium.ttf'


def _font(name, size):
    try:
        return ImageFont.truetype(os.path.join(_STATIC_DIR, 'fonts', name), size)
    except OSError:
        return ImageFont.load_default(size=size)


def _display_wh(config):
    """Return (width, height) for the e-ink canvas.

    display_width/height hold the panel's landscape-native resolution and the
    canvas is always portrait, so the two are swapped.
    """
    w = int(config.get('display_width',  800))
    h = int(config.get('display_height', 480))
    return h, w


def _blank(config):
    img = Image.new('RGB', _display_wh(config), _BACKGROUND)
    return img, ImageDraw.Draw(img)


def _save(img, filename):
    """Store a screen for the display worker. Returns (image, path)."""
    os.makedirs(_CACHE_DIR, exist_ok=True)
    path = os.path.join(_CACHE_DIR, filename)
    img.save(path, compress_level=1)
    return img, path


def _scaled(img, *sizes):
    """Each (at 480 px, at least) size in proportion to the image's shorter edge."""
    base = min(img.size)
    return [max(smallest, base * size // 480) for size, smallest in sizes]


def _qr_image(data, size):
    """A QR code of size×size pixels, black on white."""
    # A small code has less error correction, which makes its cells larger and
    # so easier to scan.
    correction = (qrcode.constants.ERROR_CORRECT_L if size < 200
                  else qrcode.constants.ERROR_CORRECT_M)
    qr = qrcode.QRCode(version=None, error_correction=correction, box_size=10, border=2)
    qr.add_data(data)
    qr.make(fit=True)
    code = qr.make_image(fill_color=_QR_INK, back_color=_BACKGROUND).convert('RGB')
    return code.resize((size, size), Image.NEAREST)


def _paste_qr(img, draw, data, size, cx, y, padding):
    """Put a QR code, on a card with this padding, centred at cx."""
    x = cx - size // 2
    draw.rounded_rectangle([x - padding, y - padding, x + size + padding, y + size + padding],
                           radius=8, fill=_CARD)
    img.paste(_qr_image(data, size), (x, y))


def _text_size(font, text):
    left, top, right, bottom = font.getbbox(text)
    return right - left, bottom - top


def _centered(draw, cx, y, text, font, fill):
    """Draw text horizontally centred at cx. Returns its height."""
    width, height = _text_size(font, text)
    draw.text((cx - width // 2, y), text, font=font, fill=fill)
    return height


def _wrap_text(text, font, max_width):
    """Word-wrap `text` into lines that fit within `max_width` pixels."""
    words = text.split()
    if not words:
        return [text]
    lines = []
    current = words[0]
    for word in words[1:]:
        candidate = f'{current} {word}'
        if _text_size(font, candidate)[0] <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = word
    return [*lines, current]


def _brand_title(draw, cx, y, size):
    """Draw the brand word, in two colors, centred at cx."""
    font = _font(_BRAND_FONT, size)
    mem_width, paper_width = (_text_size(font, part)[0] for part in ('mem', 'paper'))
    x = cx - (mem_width + paper_width) // 2
    draw.text((x, y), 'mem', font=font, fill=_TEXT)
    draw.text((x + mem_width, y), 'paper', font=font, fill=_ORANGE)


def _wifi_qr_uri(ssid, password):
    """The WIFI: URI a phone camera turns into a join prompt.

    T:WPA covers WPA2-PSK - the spec has no separate WPA2 token, and every
    scanner reads it as the PSK case. Semicolons, commas, colons, backslashes
    and quotes have to be escaped inside the fields; the generated credentials
    never contain any, but a hand-set SSID could.
    """
    def esc(value):
        return ''.join('\\' + ch if ch in '\\;,:"' else ch for ch in str(value or ''))

    if not password:
        return f'WIFI:T:nopass;S:{esc(ssid)};;'
    return f'WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};;'


def _password_line(font, password, max_width):
    """The passphrase behind a label that leaves it room on one line.

    The label names the box in a phone's Wi-Fi dialog. The full word does not
    always fit beside a 24-character passphrase on a 480px panel, so the label
    is what shortens - never the passphrase, which has to be transcribable
    character for character.
    """
    text = f'Password: {password}'
    return text if _text_size(font, text)[0] <= max_width else f'Pwd: {password}'


def render_hotspot_screen(ssid, password, portal_url, config):
    """The two hotspot QR codes on a screen of their own, one below the other.

    The first joins the WPA2 network, passphrase and all; that is printed
    underneath for anyone whose camera will not scan. The second is just the
    setup address, as being on the network is what grants access to it.

    Returns (PIL Image, path).
    """
    img, draw = _blank(config)
    width, height = img.size
    cx = width // 2
    pad = max(10, min(img.size) // 40)
    sz_title, sz_sub, sz_step, sz_data, sz_mono = _scaled(
        img, (48, 40), (20, 17), (20, 16), (18, 15), (16, 13))
    f_step = _font(_BOLD_FONT, sz_step)
    f_data = _font(_REGULAR_FONT, sz_data)
    f_mono = _font(_MONO_FONT, sz_mono)

    y = pad
    _brand_title(draw, cx, y, sz_title)
    y += sz_title + 4
    _centered(draw, cx, y, 'WiFi Setup', _font(_REGULAR_FONT, sz_sub), _MUTED)
    y += sz_sub + pad

    sections = (
        (_wifi_qr_uri(ssid, password), '[1] Join WiFi',
         [(f'SSID: {ssid}', f_data, _TEXT),
          (_password_line(f_mono, password, width - pad * 2), f_mono, _MUTED)]),
        (portal_url, '[2] Open setup page',
         [(portal_url.split('?')[0], f_mono, _TEXT),
          ('No internet is normal: stay connected', f_data, _MUTED)]),
    )
    section_height = (height - y - pad) // 2
    for data, step, lines in sections:
        labels_height = sz_step + 4 + sum(_text_size(font, 'Ag')[1] + 4 for _, font, _ in lines)
        qr_size = max(80, section_height - labels_height - pad * 2)
        qr_y = y + pad // 2
        _paste_qr(img, draw, data, qr_size, cx, qr_y, padding=4)

        line_y = qr_y + qr_size + pad // 2
        _centered(draw, cx, line_y, step, f_step, _TEXT)
        line_y += sz_step + 4
        for text, font, color in lines:
            line_y += _centered(draw, cx, line_y, text, font, color) + 4
        y += section_height

    return _save(img, 'onboarding_hotspot.png')


def stamp_qr_codes_on_image(base_img, ssid, password, portal_url, config):
    """The two hotspot QR codes side by side over the block height of an image.

    Returns (PIL Image, path) and leaves the image itself as it is.
    """
    img = base_img.copy()
    draw = ImageDraw.Draw(img)
    width, height = img.size
    sz_label, sz_mono = _scaled(img, (16, 13), (14, 12))
    f_label = _font(_BOLD_FONT, sz_label)
    f_mono = _font(_MONO_FONT, sz_mono)

    # Exactly the area the renderer draws the block height in: this is its
    # ui_scale, see ImageRenderer._apply_layout_settings.
    base_w, base_h = (480, 800) if height > width else (800, 480)
    ui_scale = max(0.75, min(3.0, width / base_w, height / base_h))
    area = max(100, int(round(int(config.get('block_height_area', 180)) * ui_scale)))
    top = height - area
    draw.rectangle([0, top, width, height], fill=_BACKGROUND)

    pad = max(8, min(img.size) // 60)
    label_height = _text_size(f_label, 'Ag')[1]
    line_height = _text_size(f_mono, 'Ag')[1]
    text_height = pad + label_height + 4 + 4 + line_height * 2 + 8 + pad
    qr_size = max(60, min(area - text_height, (width - pad * 3) // 2))

    label_y = top + pad
    qr_y = label_y + label_height + 4
    info_y = qr_y + qr_size + 4
    columns = (
        (width // 4, '1. Connect to WiFi', _wifi_qr_uri(ssid, password),
         [(f'SSID: {ssid}', _TEXT),
          (_password_line(f_mono, password, width // 2 - pad * 2), _MUTED)]),
        (3 * width // 4, '2. Open setup page', portal_url,
         [(portal_url.split('?')[0], _TEXT),
          ('No internet is normal', _MUTED)]),
    )
    for cx, label, data, lines in columns:
        _centered(draw, cx, label_y, label, f_label, _TEXT)
        img.paste(_qr_image(data, qr_size), (cx - qr_size // 2, qr_y))
        for n, (text, color) in enumerate(lines):
            _centered(draw, cx, info_y + n * (line_height + 2), text, f_mono, color)

    return _save(img, 'onboarding_hotspot.png')


def render_notice_screen(title, lines, config):
    """A plain text screen: the brand, a title and a few wrapped lines.

    For the cases where the panel is the only thing anyone can see, such as a
    setup hotspot that failed to start on a device with no network yet.

    Returns (PIL Image, path).
    """
    img, draw = _blank(config)
    width, height = img.size
    cx = width // 2
    pad = max(10, min(img.size) // 20)
    sz_brand, sz_title, sz_text = _scaled(img, (48, 40), (26, 20), (18, 15))
    f_title = _font(_BOLD_FONT, sz_title)
    f_text = _font(_REGULAR_FONT, sz_text)

    y = height // 4
    _brand_title(draw, cx, y, sz_brand)
    y += sz_brand + pad
    for line in _wrap_text(title, f_title, width - pad * 2):
        _centered(draw, cx, y, line, f_title, _TEXT)
        y += sz_title + 6
    y += pad // 2
    for i, text in enumerate(lines):
        for line in _wrap_text(str(text), f_text, width - pad * 2):
            _centered(draw, cx, y, line, f_text, _MUTED if i else _TEXT)
            y += sz_text + 6
        y += 6

    return _save(img, 'notice.png')


def _draw_thanks(img, draw, text, size, mascot_height, pad):
    """The mascot in the bottom left corner, with a thank-you next to it."""
    width, height = img.size
    with Image.open(os.path.join(_STATIC_DIR, 'images', 'pepe_clown.png')) as source:
        mascot = source.convert('RGBA')
    mascot_width = int(mascot.width * mascot_height / mascot.height)
    mascot = mascot.resize((mascot_width, mascot_height), Image.LANCZOS)
    mascot_y = height - mascot_height - 5
    img.paste(mascot, (pad, mascot_y), mascot)

    x = pad + mascot_width + pad
    room = width - x - pad
    font = _font(_REGULAR_FONT, size)
    lines = _wrap_text(text, font, room)
    y = mascot_y + (mascot_height - len(lines) * (size + 4)) // 2
    for line in lines:
        _centered(draw, x + room // 2, y, line, font, _TEXT)
        y += size + 4


def render_connected_screen(access_url, config, timeout_seconds=180, translations=None):
    """The address of the dashboard, as a QR code and as text.

    Returns (PIL Image, path).
    """
    t = translations or {}
    countdown = t.get('onboarding_disappears', 'This page disappears in {seconds} seconds.')
    img, draw = _blank(config)
    width, height = img.size
    cx = width // 2
    pad = max(10, min(img.size) // 40)
    card_pad = 8
    qr_size = min(img.size) // 2
    sz_title, sz_welcome, sz_sub, sz_step, sz_mono, sz_note, mascot_height = _scaled(
        img, (48, 40), (22, 18), (20, 17), (18, 15), (14, 12), (16, 14), (100, 60))

    # What the content leaves goes evenly into the four gaps between its groups.
    qr_block = qr_size + card_pad * 2
    content = (sz_title + sz_sub + sz_step + qr_block + sz_mono
               + mascot_height + sz_note + pad)
    margin = max(pad, (height - content - pad * 2) // 4)

    y = pad
    _brand_title(draw, cx, y, sz_title)
    y += sz_title + margin
    _centered(draw, cx, y, t.get('onboarding_connected', 'Successfully connected to your network'),
              _font(_BOLD_FONT, sz_sub), _GREEN)
    y += sz_sub + margin
    _centered(draw, cx, y, t.get('onboarding_open_portal', 'Connect to the web portal:'),
              _font(_BOLD_FONT, sz_step), _TEXT)
    y += sz_step + pad
    _paste_qr(img, draw, access_url, qr_size, cx, y + card_pad, padding=card_pad)
    y += qr_block + pad
    _centered(draw, cx, y, access_url, _font(_MONO_FONT, sz_mono), _TEXT)
    y += sz_mono

    # Halfway between the address and the bottom row.
    _centered(draw, cx, y + (height - mascot_height - y - sz_note) // 2,
              countdown.format(seconds=timeout_seconds), _font(_REGULAR_FONT, sz_note), _TEXT)
    _draw_thanks(img, draw, t.get('onboarding_thank_you', 'Thank you for supporting this project!'),
                 sz_welcome, mascot_height, pad)

    return _save(img, 'onboarding_connected.png')
