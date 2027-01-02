"""Background fetch of posts from the Nostr accounts the operator follows,
and the live subscriptions that make most of those fetches unnecessary.
"""

import threading
import time

from lib.nostr_images import FETCH_INTERVAL_SECONDS, configured_accounts, get_store

# Settings whose change should not wait for the next fetch: a newly added
# account should show its posts, a removed one lose them, now.
NOSTR_FETCH_KEYS = ('nostr_enabled', 'nostr_accounts', 'nostr_relays', 'nostr_use_tor',
                    'nostr_pool_minutes', 'nostr_live', 'nostr_skip_sensitive',
                    'nostr_max_per_account')

# With live subscriptions connected, a fetch only catches up on what a dropped
# connection may have missed.
CATCHUP_INTERVAL_SECONDS = 30 * 60
# A post arriving live redoes the next block's pre-render at most this often:
# a busy hour must not keep a Pi Zero rendering.
_RERENDER_MIN_SECONDS = 60


class NostrMixin:
    """Fetches while Nostr is switched on - every FETCH_INTERVAL_SECONDS, or
    every CATCHUP_INTERVAL_SECONDS while live subscriptions are connected."""

    _nostr_wake = None  # set to fetch now; None until the fetcher is started
    _nostr_rerender_at = 0

    def _start_nostr_fetcher(self):
        if self._nostr_wake is not None:
            return
        self._nostr_wake = threading.Event()
        self._nostr_restart_live = True
        from lib.nostr_live import get_live
        live = get_live(on_new_post=self._on_new_nostr_post)
        threading.Thread(target=self._nostr_fetch_loop, args=(live,), name='nostr-fetch', daemon=True).start()

    def _nostr_fetch_loop(self, live):
        # Requests sent before the network question is settled only fail, and
        # cost the Pi Zero CPU.
        self._startup_wifi_check_done.wait(timeout=90)
        while True:
            config = self.config
            if config.get('nostr_enabled', False):
                # Also without accounts, to clear out the posts of removed ones.
                log = {} if configured_accounts(config) else {'log': lambda *_: None}
                get_store().fetch(config, **log)
                # After the fetch: the profiles it loaded say which relays the
                # accounts write to, and the live plan uses them.
                if self._nostr_restart_live:
                    self._nostr_restart_live = False
                    live.restart(config)
            else:
                live.stop()
                self._nostr_restart_live = True
            self._nostr_wake.wait(CATCHUP_INTERVAL_SECONDS if live.any_connected()
                                  else FETCH_INTERVAL_SECONDS)
            self._nostr_wake.clear()

    def trigger_nostr_fetch(self):
        """Run a fetch now instead of at the next interval, and renew the live
        subscriptions - called when the Nostr settings change."""
        if self._nostr_wake is not None:
            self._nostr_restart_live = True
            self._nostr_wake.set()

    def _on_new_nostr_post(self, post):
        """A post just arrived live. If the image prepared for the next block
        is a meme or a repeat, prepare it again so the new post is shown."""
        if not self.config.get('nostr_enabled', False):
            return
        now = time.time()
        if now - self._nostr_rerender_at < _RERENDER_MIN_SECONDS:
            return
        store = get_store()
        choice = self._prerender_choice
        chosen = choice.get('meme_path') if choice else None
        if chosen and store.is_unseen_choice(chosen):
            return      # the next block already shows a post nobody has seen yet
        self._nostr_rerender_at = now
        # Give back the turn of whatever was picked for that block and will
        # now not be shown.
        if chosen:
            store.revert_pick(chosen)
        self._prerender_choice = None
        with self._precache['lock']:
            pending = self._precache['next_meme_path']
            if pending:
                store.revert_pick(pending)
            self._precache['next_meme_path'] = None
            self._precache['selected_block_types'] = None
        self._invalidate_prerender()
        print(f'🟣 Nostr live: new post {post["key"][:12]} - preparing the next block again')
        threading.Thread(target=self._prerender_next_block, daemon=True).start()
