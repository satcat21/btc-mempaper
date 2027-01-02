"""The data at rest that is sealed against a Tang server on the LAN: opening the
store at startup, or later once the server answers.
"""
from managers.tang_store import get_shared_store
import threading
import time


class SealingMixin:
    """Opening the sealed store and reporting while it is locked."""

    tang_store = None  # set by _open_tang_store()

    # Retry cadence for a server that was not reachable at startup. Starts short
    # because the usual cause is wlan0 still associating, and backs off so that
    # an absent server is not polled every few seconds forever.
    TANG_RETRY_START_SECONDS = 5
    TANG_RETRY_MAX_SECONDS = 300

    def _open_tang_store(self):
        """Unlock the sealed store, or keep trying in the background.

        Once here rather than per read: clevis is a shell script and costs
        100-300 ms per call on a Pi Zero. Afterwards the key stays in memory.
        With Tang disabled every call of the store is a pass-through. While the
        server cannot be reached the store refuses to write, so that an outage
        does not quietly produce clear text.
        """
        self._tang_locked_logged = set()
        # The instance the config and cache managers use as well. With two of
        # them, one could seal writes while the other passes them through.
        self.tang_store = get_shared_store(self.config_manager)
        if not self.tang_store.unlock():
            print(f"🔒 Tang: {self.tang_store.reason}")
            print("🔒 Sealed data stays unavailable until the Tang server returns")
            # On a cold boot this runs before wlan0 has associated, so the
            # server is usually reachable a few seconds later.
            threading.Thread(target=self._retry_tang_unlock, name='tang-unlock-retry', daemon=True).start()
            return
        if not self.tang_store.is_ready():
            return
        print("🔓 Tang: sealed store unlocked")
        # The configuration was loaded before the store was open, so its sealed
        # fields are empty. Without admin_users every login would be refused.
        self.config_manager._reload_config_from_file()
        self.config = self.config_manager.get_current_config()
        self._seal_clear_files()

    def _seal_clear_files(self):
        """Seal what is still in the clear, e.g. after a fault during a write."""
        try:
            outcome = self.tang_store.enable()
            if outcome['sealed']:
                print(f"🔐 Tang: sealed {len(outcome['sealed'])} file(s) "
                      f"found in clear text: {outcome['sealed']}")
            for failure in outcome['failed']:
                print(f"⚠️ Tang: could not seal {failure['label']}: {failure['error']}")
        except Exception as e:
            print(f"⚠️ Tang: re-seal check failed: {e}")

    def _retry_tang_unlock(self):
        """Keep trying to unlock until the server answers."""
        delay = self.TANG_RETRY_START_SECONDS
        while True:
            time.sleep(delay)
            if not self.tang_store.is_enabled():
                return  # switched off while we waited
            try:
                if self.tang_store.unlock() and self.tang_store.is_ready():
                    print("🔓 Tang: server reachable — sealed store unlocked")
                    self._tang_locked_logged.clear()
                    self._on_tang_unlocked()
                    return
            except Exception as e:
                print(f"⚠️ Tang retry failed: {e}")
            delay = min(delay * 2, self.TANG_RETRY_MAX_SECONDS)

    def _on_tang_unlocked(self):
        """Recover the state that could not be loaded while sealed.

        Startup ran with the sensitive config and caches unavailable, so the
        copies in memory are empty. The reload hands the new configuration to
        its change callbacks.
        """
        self.config_manager._reload_config_from_file()
        print("🔄 Tang: configuration reloaded from the sealed store")
        self._seal_clear_files()
        try:
            self._load_donations()
        except Exception as e:
            print(f"⚠️ Tang: could not reload donations: {e}")
        # While the screen for a completed Wi-Fi setup is up, the image drawn
        # after it takes over the panel.
        if self._eink_push_owed and not self._onboarding_connected_active:
            self._push_eink_image()
        self._emit_new_image()

    def _log_tang_locked_once(self, what):
        """Report a skipped sealed write once per kind, until the store unlocks.

        Every reader and writer hits this while the Tang server is down.
        """
        if what not in self._tang_locked_logged:
            self._tang_locked_logged.add(what)
            print(f"🔒 Tang unavailable — {what}")

    def _sealing_active(self):
        """True when rendered images must not be written to the card in clear."""
        return self.tang_store.is_enabled()
