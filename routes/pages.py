"""Rendered pages: dashboard image, dashboard, config and login.
"""

from flask import redirect
from flask import render_template
from flask import request
from flask import send_file
from flask import url_for
from managers.auth_manager import allow_public_or_auth
from managers.auth_manager import require_web_auth
from managers.tang_store import TangLocked
from services.installed_version import known_version
from utils.translations import translations
from utils.route_group import RouteGroup, guarded
import io
import os
import threading
import time

routes = RouteGroup()
register = routes.register

public_or_signed_in = guarded(lambda app: allow_public_or_auth(app.auth_manager, app.config_manager))
signed_in_page = guarded(lambda app: require_web_auth(app.auth_manager))


def _placeholder_response(self):
    """Something renderable, for when the real image cannot be served."""
    placeholder_img = self._generate_placeholder_image()
    buf = io.BytesIO()
    placeholder_img.save(buf, format='PNG')
    buf.seek(0)
    return send_file(buf, mimetype='image/png')


@routes.route('/image')
@public_or_signed_in
def image(self):
    """Return current dashboard image (optimized for fast serving)."""
    if not os.path.exists(self.current_image_path):
        print("⚠️ No cached image - generating placeholder and starting background generation")
        try:
            threading.Thread(target=self._background_image_generation, daemon=True).start()
            return _placeholder_response(self)
        except Exception as e:
            print(f"❌ Failed to generate placeholder image: {e}")
            return "Image generation failed", 503

    # An outdated image is better than none while the new one is drawn.
    if self._has_valid_cached_image():
        _log_image_served(self, request.remote_addr)
    else:
        print(f"📷 Serving cached image, starting background refresh (client: {request.remote_addr})")
        threading.Thread(target=self._background_image_generation, daemon=True).start()

    accepts_webp = 'image/webp' in request.headers.get('Accept', '')
    if accepts_webp and os.path.exists(self.current_webp_image_path):
        return _image_response(self, self.current_webp_image_path, 'image/webp')
    return _image_response(self, self.current_image_path, 'image/png')


def _log_image_served(self, client_ip):
    """Log a client's requests at most once every five minutes."""
    log = self.__dict__.setdefault('_last_image_serve_log', {})
    now = time.time()
    if now - log.get(client_ip, 0) > 300:
        print(f"📷 Serving up-to-date cached image (client: {client_ip})")
        log[client_ip] = now


def _image_response(self, path, mimetype):
    """An image file, or 304 when the client already has this version of it."""
    etag = f'"{int(os.path.getmtime(path))}-{mimetype}"'
    if request.headers.get('If-None-Match') == etag:
        return '', 304

    source = path
    if self._sealing_active():
        # The file on disk is ciphertext, so it is opened here and the
        # decrypted copy exists only for the duration of the response.
        try:
            data = self.tang_store.read_file(path)
        except TangLocked:
            # A known state, not a fault, and this route is polled: letting it
            # raise would put a traceback in the journal several times a minute.
            self._log_tang_locked_once('dashboard image not served')
            return _placeholder_response(self)
        if not data:
            return '', 404
        source = io.BytesIO(data)

    response = send_file(source, mimetype=mimetype)
    # Revalidating on every load costs a 304 without a body. With a max-age the
    # browser would show a stale image after a change within a block, since the
    # URL only changes with the block height.
    response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    response.headers['ETag'] = etag
    return response


@routes.route('/')
@public_or_signed_in
def dashboard(self):
    """Serve the main dashboard web page."""
    if self._is_setup_mode_enabled() and not self.auth_manager.is_authenticated():
        return redirect(url_for('setup_wifi_page'))

    display_status = self._display_state()
    display_icon = {"enabled": "🖥️", "error": "⚠️"}.get(display_status, "🚫")

    lang = self.config.get("language", "en")
    current_translations = translations.get(lang, translations["en"])

    block_height = self.current_block_height if self.current_block_height else 0

    # Check if user is authenticated (for showing/hiding logout button)
    is_authenticated = self.auth_manager.is_authenticated()

    # Compute actual web-image pixel dimensions for the img width/height hint.
    # display_width/height are the physical display resolution (e.g. 960×680 for
    # 13.3E, 800×480 for 7.3F); the dashboard is always portrait, so the shorter
    # side is the width.
    _dw = self.config.get("display_width", 800)
    _dh = self.config.get("display_height", 480)
    img_w, img_h = min(_dw, _dh), max(_dw, _dh)

    return render_template('dashboard.html',
                         translations=current_translations,
                         display_icon=display_icon,
                         e_ink_enabled=self.e_ink_enabled,
                         block_height=block_height,
                         is_authenticated=is_authenticated,
                         lang=lang,
                         show_wallet=self.config.get('show_wallet_balances_block', False),
                         show_bitaxe=self.config.get('show_bitaxe_block', False),
                         show_donations=self.config.get('show_donation_block', False),
                         dark_mode=self.config.get('color_mode_dark', False),
                         # The dashboard has no config object of its own, so
                         # the one setting its toasts need is handed over.
                         number_format=self.config.get('number_format', 'eu'),
                         img_width=img_w,
                         img_height=img_h)


@routes.route('/config')
@signed_in_page
def config_page(self):
    """Serve the configuration page."""
    lang = self.config.get("language", "en")
    current_translations = translations.get(lang, translations["en"])

    return render_template('config.html',
                         translations=current_translations,
                         all_translations=translations,
                         lang=lang,
                         installed_version=known_version(),
                         dark_mode=self.config.get('color_mode_dark', False))


@routes.route('/login')
def login_page(self):
    """Serve the login page."""
    # If already authenticated, redirect to config page
    if self.auth_manager.is_authenticated():
        return redirect(url_for('config_page'))

    lang = self.config.get("language", "en")
    current_translations = translations.get(lang, translations["en"])

    return render_template('login.html', translations=current_translations,
                         lang=lang,
                         dark_mode=self.config.get('color_mode_dark', False),
                         public_dashboard=self.config.get('public_dashboard', False))
