"""Where the rendered images live: in memory for the web clients, on disk for a
restart and for the display worker, and sealed there while Tang is on.
"""
from managers.tang_store import TangLocked
from utils.webp_probe_cache import cached_probe
import base64
import contextlib
import io
import os
import subprocess
import sys
import threading


def _probe_webp_encoding():
    """Whether Pillow can encode WebP here.

    On ARMv6 (Pi Zero 1WH) the encoder can hold NEON instructions, which kill
    the process with SIGILL. No except clause catches that, so the attempt is
    made in a subprocess.
    """
    try:
        return subprocess.run(
            [sys.executable, '-c',
             'from PIL import Image; import io; '
             'img=Image.new("RGB",(1,1)); buf=io.BytesIO(); img.save(buf,"WEBP")'],
            capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


WEBP_ENCODING_OK = cached_probe('encode_ok', _probe_webp_encoding)
if not WEBP_ENCODING_OK:
    print("⚠️  WebP encoding disabled (SIGILL on ARMv6 + NEON-compiled libwebp). Falling back to PNG.")

# The display worker is a separate process without the key, so a sealed e-ink
# image is handed to it decrypted on a tmpfs: that copy stays in RAM and never
# reaches the SD card. /run/shm is the same mount on some images.
_EINK_RAM_PATH = next((os.path.join(directory, 'mempaper-eink.png')
                       for directory in ('/dev/shm', '/run/shm') if os.path.isdir(directory)), None)


def _encode(image, **save_kwargs):
    buffer = io.BytesIO()
    image.save(buffer, **save_kwargs)
    return buffer.getvalue()


def _data_uri(png):
    return f'data:image/png;base64,{base64.b64encode(png).decode()}'


def _write_ram_copy(data):
    with open(_EINK_RAM_PATH, 'wb') as f:
        os.chmod(_EINK_RAM_PATH, 0o600)
        f.write(data)


class ImageStoreMixin:
    """Keeping, sealing and sending the rendered images."""

    # The stored e-ink image was due while it could not be unsealed.
    _eink_push_owed = False

    def _write_rendered_image(self, pil_image, path, **save_kwargs):
        """Encode a rendered image and persist it, sealed when Tang is on.

        The caller names the format: PIL cannot infer it without the path.
        """
        self._write_image_bytes(_encode(pil_image, **save_kwargs), path)

    def _write_image_bytes(self, data, path):
        """Persist encoded image bytes, sealed when Tang is on."""
        if not self._sealing_active():
            with open(path, 'wb') as f:
                f.write(data)
            return
        # Best effort while Tang is down: the image is in RAM already, so a
        # skipped write costs a re-render after a restart. Writing it unsealed
        # would defeat the point.
        try:
            self.tang_store.write_file(path, data)
        except TangLocked:
            self._log_tang_locked_once(f'{os.path.basename(path)} not persisted')

    def _read_rendered_image(self, path):
        """Bytes of a rendered image, opening it if sealed. None when absent."""
        if self._sealing_active():
            return self.tang_store.read_file(path)
        try:
            with open(path, 'rb') as f:
                return f.read()
        except FileNotFoundError:
            return None

    def _write_eink_image(self, eink_img):
        """Persist the e-ink render where the display worker can read it."""
        data = _encode(eink_img, format='PNG', compress_level=1)
        if self._sealing_active():
            if not _EINK_RAM_PATH:
                raise RuntimeError('No tmpfs available for the sealed e-ink image')
            # First, so that the panel keeps updating even while the sealed
            # copy cannot be written.
            _write_ram_copy(data)
        self._write_image_bytes(data, self.current_eink_image_path)

    def _eink_worker_path(self):
        """The path of the e-ink image for the display worker.

        After a restart the readable copy is made from the sealed one.
        """
        if not self._sealing_active() or not _EINK_RAM_PATH:
            return self.current_eink_image_path
        if not os.path.exists(_EINK_RAM_PATH):
            if not (data := self.tang_store.read_file(self.current_eink_image_path)):
                return self.current_eink_image_path
            _write_ram_copy(data)
        return _EINK_RAM_PATH

    def _push_eink_image(self):
        """Show the stored e-ink image on the panel, or once it can be unsealed."""
        try:
            path = self._eink_worker_path()
        except TangLocked:
            self._eink_push_owed = True
            self._log_tang_locked_once('e-ink image not shown')
            return
        self._eink_push_owed = False
        self._display_on_epaper_async(path, self.current_block_height, self.current_block_hash)

    def _cache_web_image(self, img):
        """Keep the web image in RAM, ready to send.

        Returns the PNG bytes, so that persisting the same image does not have
        to encode it a second time.
        """
        png = _encode(img, format='PNG', compress_level=1)
        self._cached_web_image_base64 = _data_uri(png)
        return png

    def _get_web_image_base64(self):
        """The web image as a data URI, or None if there is none yet."""
        if not self._cached_web_image_base64:
            # After a restart, before anything has been rendered.
            if png := self._read_rendered_image(self.current_image_path):
                self._cached_web_image_base64 = _data_uri(png)
        return self._cached_web_image_base64

    def _write_web_image(self, web_img, png):
        """Write the web image as PNG, and as WebP where Pillow can encode it."""
        try:
            self._write_image_bytes(png, self.current_image_path)
            if WEBP_ENCODING_OK:
                try:
                    self._write_rendered_image(web_img, self.current_webp_image_path, format='WEBP', quality=82, method=4)
                except Exception:
                    with contextlib.suppress(OSError):
                        os.remove(self.current_webp_image_path)
        except Exception as e:
            print(f"⚠️ Background image save failed: {e}")

    def _publish_web_image(self, web_img):
        """Serve this web image from RAM now and persist it in the background.

        The copy on disk is only there for a restart to come back to.
        """
        png = self._cache_web_image(web_img)
        threading.Thread(target=self._write_web_image, args=(web_img, png), daemon=True).start()

    def _emit_new_image(self):
        """Send the current image to every open dashboard."""
        try:
            image_data = self._get_web_image_base64()
            if not image_data:
                print("⚠️ No image to send to web clients")
                return
            if self.socketio:
                self.socketio.emit('new_image', {'image': image_data})
                print("📶 New image sent to web clients via WebSocket")
        except Exception as e:
            print(f"⚠️ Failed to send image to web clients: {e}")
