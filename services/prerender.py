"""The image for the next block, drawn before the block arrives so that only the
hash frame is left to add when it does.
"""
from datetime import datetime
import os
import threading
import time

_MAX_AGE_SECONDS = 3600
_PLACEHOLDER_HASH = "0" * 64  # for the hash frame, which is drawn later


def empty_prerender():
    """What is known about the waiting image while there is none."""
    return {
        'block_height': None,
        'eink_img': None,
        'web_img': None,
        'meme_path': None,
        'displayed_blocks': None,
        'readings': None,        # what it prints, see _shown_readings()
        'mode_signature': None,  # layout mode it was drawn for
        'timestamp': 0,
        'lock': threading.Lock(),  # one pre-render at a time
    }


class PrerenderMixin:
    """Drawing the next block's image ahead of time and using it."""

    def _get_prerender_mode_signature(self):
        """The settings a pre-render is only usable under.

        OPSec decides which of two unrelated pictures the e-ink half holds: the
        dashboard, or a cover photo carrying no block data at all.
        """
        return {key: bool(self.config.get(key, False))
                for key in ("prioritize_large_scaled_meme", "opsec_mode_enabled")}

    def _prerender_next_block(self):
        """Render the dashboard for the expected next block, if not done already.

        Runs in the background after every block, and again when a reading the
        image shows has changed.
        """
        waiting = self._prerendered
        if not waiting['lock'].acquire(blocking=False):
            return  # another pre-render is running
        try:
            if self.current_block_height is None:
                return
            height = int(self.current_block_height) + 1
            mode = self._get_prerender_mode_signature()
            if (waiting['block_height'] == height and waiting['web_img'] is not None
                    and waiting['mode_signature'] == mode):
                return

            meme, selected = self._image_choice(height, mode)
            readings = self._get_precached_data()
            self.image_renderer._donation_data = self._get_active_donation()
            web_img, eink_img, content_path, displayed_blocks = self._render_ahead(
                height, meme, selected, readings)

            # Kept as pixels: encoding before the hash frame is drawn would be
            # work thrown away.
            waiting.update({
                'block_height': height,
                'eink_img': eink_img,
                'web_img': web_img,
                'meme_path': content_path,
                'displayed_blocks': displayed_blocks,
                'readings': self._shown_readings(
                    displayed_blocks, readings['precached_price'], readings['precached_bitaxe'],
                    readings['precached_fee'], readings['precached_network']),
                'timestamp': time.time(),
                'mode_signature': mode,
            })
            self._prerender_choice = {'height': height, 'meme_path': content_path,
                                      'selected': selected, 'mode': mode}
            print(f"🚀 Pre-rendered image ready for next block {height}")
        except Exception as e:
            print(f"⚠️ Pre-render failed: {e}")
        finally:
            waiting['lock'].release()

    def _image_choice(self, height, mode):
        """(meme, info blocks) for the image of this height; None for no choice yet.

        The image chosen for a height survives a re-render. Picking afresh each
        time would spend the turn of a meme or Nostr post nobody has seen.
        """
        choice = self._prerender_choice
        if (choice and choice['height'] == height and choice['meme_path']
                and os.path.exists(choice['meme_path'])):
            # The info blocks were fitted for the layout of that render.
            return choice['meme_path'], choice['selected'] if choice['mode'] == mode else None
        # Taken out, so that the next _update_precache_data picks a new one.
        with self._precache['lock']:
            picked = self._precache['next_meme_path'], self._precache['selected_block_types']
            self._precache['next_meme_path'] = None
            self._precache['selected_block_types'] = None
        return picked

    def _render_ahead(self, height, meme, selected, readings):
        """Draw both images for a block that does not exist yet.

        Rendering records the fee reading against the height drawn. That entry
        is dropped again: the block height color preview of the settings page
        takes the highest recorded height for the chain tip.
        """
        renderer = self.image_renderer
        fee_key = str(height)
        recorded = fee_key in renderer.block_fee_cache
        try:
            return renderer.render_dual_images(
                height,
                _PLACEHOLDER_HASH,
                mempool_api=self.mempool_api,
                override_content_path=meme,
                # An empty list means nothing was chosen; the renderer then
                # chooses on its own.
                preserve_info_blocks=selected or None,
                skip_hash_frame=True,
                **readings
            )
        finally:
            if not recorded:
                renderer.block_fee_cache.pop(fee_key, None)

    def _prerender_usable(self, block_height):
        """Whether the waiting image can be shown for this block."""
        waiting = self._prerendered
        if waiting['block_height'] != block_height or waiting['web_img'] is None:
            return False
        if waiting['mode_signature'] != self._get_prerender_mode_signature():
            print("⚠️ Pre-render mode mismatch detected — regenerating with current config")
            return False
        age = time.time() - waiting['timestamp']
        if age > _MAX_AGE_SECONDS:
            print(f"⚠️ Pre-rendered image for block {block_height} is {age:.0f}s old, regenerating")
            return False
        # It prints the date, and the holiday of that day.
        drawn_on, today = datetime.fromtimestamp(waiting['timestamp']).date(), datetime.now().date()
        if drawn_on != today:
            print(f"⚠️ Pre-rendered image is from {drawn_on}, today is {today} — regenerating")
            return False
        print(f"⚡ Using pre-rendered image for block {block_height} (ready {age:.1f}s ago)")
        return True

    def _use_prerendered_image(self, block_height, block_hash):
        """Show the waiting image for this block. Returns False if there is no usable one."""
        if not self._prerender_usable(block_height):
            return False
        waiting = self._prerendered
        # Taken over rather than copied, as each holds megabytes of pixels. A
        # failure below leaves nothing half-drawn to be used later.
        web_img, eink_img = waiting['web_img'], waiting['eink_img']
        waiting.update({'block_height': None, 'web_img': None, 'eink_img': None})

        renderer = self.image_renderer
        renderer._apply_layout_settings()
        renderer.patch_hash_frame_on_image(web_img, block_hash, web_quality=True)
        web_png = self._cache_web_image(web_img)

        self.current_meme_path = waiting['meme_path']
        self.displayed_info_blocks = waiting['displayed_blocks']
        self.current_block_height = block_height
        self.current_block_hash = block_hash
        self.image_is_current = True
        self._emit_new_image()

        if self.e_ink_enabled and eink_img is not None:
            # Under OPSec this is a cover photo, and a hash frame would print
            # the block height on the image that is there to hide it.
            if not self.config.get("opsec_mode_enabled", False):
                renderer.patch_hash_frame_on_image(eink_img, block_hash, web_quality=False)
            self._write_eink_image(eink_img)
            self._push_eink_image()

        def persist():
            self._write_web_image(web_img, web_png)
            self._deferred_save_cache_metadata()

        def prepare_next():
            self._prerender_next_block()
            self._start_wallet_refresh(block_height)

        for task in (persist, prepare_next):
            threading.Thread(target=task, daemon=True).start()
        return True
