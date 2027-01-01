"""Lightning donation state: loading and saving history, selecting the one to
display, and the webhook-relay listener that receives new events.
"""

from utils.atomic_io import atomic_write_json
from datetime import datetime, timezone
import json
import os
import threading
from urllib.parse import urlsplit


class DonationsMixin:
    """Lightning donation state, mixed into the application."""

    def _load_donations(self):
        """Load persisted donation history from disk on startup."""
        if not os.path.exists(self._donations_file):
            return
        try:
            data = self._read_donations_file()
            self._donation_history = data.get("history", [])
            self._latest_donation = self._donation_history[0] if self._donation_history else None
            # Oldest first, so that of two equal amounts the earlier one counts.
            self._highest_donation = max(reversed(self._donation_history),
                                         key=lambda d: d.get("amount_sats", 0), default=None)
            self._latest_donation_block_height = data.get("latest_donation_block_height")
            print(f"⚡ Loaded {len(self._donation_history)} donation(s) from {self._donations_file}")
        except Exception as e:
            print(f"⚠️ Could not load donations file: {e}")

    def _read_donations_file(self):
        # read_file passes a clear-text file straight through, so a history
        # written before Tang was enabled still loads.
        store = getattr(self, 'tang_store', None)
        if store is not None and store.is_enabled():
            raw = store.read_file(self._donations_file)
            return json.loads(raw.decode('utf-8')) if raw else {}
        with open(self._donations_file, "r", encoding="utf-8") as f:
            return json.load(f)

    def _blocks_since_donation(self):
        """Blocks found since the latest donation, or None if that is not known."""
        then, now = self._latest_donation_block_height, self.current_block_height
        if self._latest_donation is None or then is None or now is None:
            return None
        try:
            return int(now) - int(then)
        except (TypeError, ValueError):
            return 0  # unreadable height: show the donation rather than hide it

    def _get_active_donation(self):
        """Return the donation to display based on donation_display_mode config.

        Modes:
          latest  — always show the most-recent donation.
          highest — always show the all-time largest donation.
          auto    — show latest for 432 blocks after the last donation, then
                    highest. The dict names the choice in _effective_mode.

        The returned dict always includes:
          _guaranteed — True for the first 144 blocks (about a day) after the
                        latest donation: the renderer reserves space for it.
                        Afterwards it competes with other blocks for space.
        """
        mode = self.config.get("donation_display_mode", "latest")
        blocks_since = self._blocks_since_donation()
        effective = mode
        if mode == "auto":
            expired = self._latest_donation is None or (blocks_since or 0) > 432
            effective = "highest" if expired else "latest"

        donation = self._highest_donation if effective == "highest" else self._latest_donation
        if donation is None:
            return None
        active = {**donation, "_guaranteed": blocks_since is not None and blocks_since <= 144}
        if mode == "auto":
            active["_effective_mode"] = effective
        return active

    def _save_donations(self):
        """Persist donation history to disk, sealed when Tang is enabled.

        Amounts and donor comments say something about who is behind the
        device, so this belongs in the sealed set rather than beside the
        public chain data.
        """
        payload = {
            "history": self._donation_history,
            "latest_donation_block_height": self._latest_donation_block_height,
        }
        store = getattr(self, 'tang_store', None)
        try:
            if store is not None and store.is_enabled():
                # Sealed writes go through the store, which refuses while the
                # Tang server is unreachable rather than silently producing
                # clear text. Losing one donation update is recoverable; a
                # plaintext history on a stolen card is not.
                store.write_file(
                    self._donations_file,
                    json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8'),
                    mode=0o600,
                )
            else:
                atomic_write_json(self._donations_file, payload,
                                  ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"⚠️ Could not save donations file: {e}")

    def _process_donation_payload(self, data: dict):
        """Parse a raw LNbits payment payload and trigger display + socket updates."""
        # LNbits sends amount in millisatoshis.
        # For LNURL-pay the user's comment is in extra.comment (not memo).
        amount_msats = data.get("amount", 0)
        amount_sats = max(1, round(amount_msats / 1000)) if amount_msats else 0
        extra = data.get("extra") or {}
        message = (
            extra.get("comment")
            or extra.get("description")
            or data.get("memo")
            or data.get("comment")
            or ""
        ).strip()

        donation = {
            "amount_sats": amount_sats,
            "message": message,
            "timestamp": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
            "block_height": self.current_block_height,
        }
        self._latest_donation = donation
        self._donation_history.insert(0, donation)
        if (self._highest_donation is None or
                amount_sats > self._highest_donation.get("amount_sats", 0)):
            self._highest_donation = donation
        self._latest_donation_block_height = self.current_block_height
        self._save_donations()

        print(f"⚡ Donation received: {amount_sats} sats — \"{message}\" (block height: {self._latest_donation_block_height})")

        if self.socketio:
            self.socketio.emit('donation_received', donation, room='authenticated')

        # Refresh the display if the donation block is enabled
        if self.config.get("show_donation_block", False):
            self.image_renderer._donation_data = self._get_active_donation()
            self.image_is_current = False
            # Invalidate pre-render so next block shows updated donation
            self._invalidate_prerender()
            threading.Thread(
                target=self._background_image_generation,
                kwargs={"force_eink": True, "use_cached_block": True, "force_new_meme": True},
                daemon=True
            ).start()

    def _start_webhook_site_listener(self):
        """Start a background thread that connects to a webhook relay via WebSocket.

        The thread reconnects automatically with exponential back-off whenever
        the connection drops.  Call _restart_webhook_site_listener() to force an
        immediate reconnect with a new URL (e.g. after config change).
        """
        self._webhook_site_wake = threading.Event()  # set to interrupt a wait
        self._webhook_site_ws = None                 # the open connection, to close it on restart
        threading.Thread(target=self._webhook_listener_loop, name="webhook-relay-listener",
                         daemon=True).start()
        print("⚡ webhook relay listener thread started")

    def _webhook_listener_loop(self):
        # A first attempt before Wi-Fi is up can only fail, after a DNS lookup
        # that competes with the rest of the boot for the CPU.
        self._startup_wifi_check_done.wait(timeout=90)

        backoff = 5
        while True:
            self._webhook_site_wake.clear()
            url = self.config.get("webhook_relay_ws_url", "").strip()
            if not url:
                self._webhook_site_wake.wait(timeout=30)
                continue
            if self._listen_to_webhook_relay(url):
                backoff = 5
            print(f"⚡ webhook relay listener: reconnecting in {backoff} s…")
            self._webhook_site_wake.wait(timeout=backoff)
            backoff = min(backoff * 2, 60)

    def _listen_to_webhook_relay(self, url):
        """Read donations until the connection ends. True if it was established."""
        import websocket
        # The path of an LNbits address holds the wallet's key.
        print(f"⚡ webhook relay listener: connecting to {urlsplit(url).hostname}")
        opened = []

        def on_open(ws):
            opened.append(True)
            print("✅ webhook relay WebSocket connected")

        try:
            self._webhook_site_ws = websocket.WebSocketApp(
                url,
                on_open=on_open,
                on_message=lambda ws, raw: self._on_webhook_message(raw),
                on_error=lambda ws, err: print(f"⚠️ webhook relay WebSocket error: {err}"),
                on_close=lambda ws, code, msg: print(f"⚡ webhook relay WebSocket closed (code={code})"),
            )
            self._webhook_site_ws.run_forever(ping_interval=30, ping_timeout=10)
        except Exception as e:
            print(f"⚠️ webhook relay listener exception: {e}")
        finally:
            self._webhook_site_ws = None
        return bool(opened)

    def _on_webhook_message(self, raw):
        """A message of the relay: the payment itself, or wrapped as text."""
        try:
            outer = json.loads(raw)
            data = outer.get("payload") or outer.get("content") or outer.get("body") or ""
            if data and isinstance(data, str):
                data = json.loads(data)
            print(f"⚡ webhook relay event — data: {str(data)[:300]!r}")
            self._process_donation_payload(data)
        except Exception as e:
            print(f"⚠️ webhook relay parse error: {e} — raw: {raw[:200]!r}")

    def _restart_webhook_site_listener(self):
        """Force an immediate reconnect (e.g. after the WebSocket URL changes in config)."""
        ws = getattr(self, '_webhook_site_ws', None)
        if ws:
            try:
                ws.close()
            except Exception:
                pass
        wake = getattr(self, '_webhook_site_wake', None)
        if wake:
            wake.set()  # interrupt any sleep
