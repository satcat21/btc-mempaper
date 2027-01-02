"""Socket.IO messages that are not images: new blocks for the dashboards, miner
and found-block figures for the settings page.
"""
from lib.image_renderer import ImageRenderer
from utils.address_tables import labelled_addresses
from utils.session_emit import emit_to_sessions
import contextlib
import threading
import time
import traceback

_SATS_PER_BTC = 100_000_000


class LiveEventsMixin:
    """Messages for open dashboards and settings pages."""

    def _tell_signed_in(self, event, data):
        """Send an event to every signed-in browser. A failure only reaches the log."""
        try:
            emit_to_sessions(self, event, data)
        except Exception as e:
            print(f"⚠️ Could not send {event}: {e}")

    def _seed_bitaxe_emission_state(self):
        """Note the current miner figures, so that the next message does not
        announce them as new."""
        with contextlib.suppress(Exception):
            for ip in labelled_addresses(self.config_manager.get_current_config().get('bitaxe_miner_table')):
                info = self.image_renderer.bitaxe_api.get_miner_info(ip)
                self._last_emitted_bitaxe[ip] = {key: info.get(key, default) for key, default
                                                 in (('best_diff', 0), ('online', False))}

    def _has_authenticated_clients(self):
        """True if any client is currently in the 'authenticated' room.

        Asks Socket.IO, which maintains the membership. On any error a client is
        assumed, so that a library change costs wasted requests rather than a
        dead config page.
        """
        try:
            participants = self.socketio.server.manager.get_participants('/', 'authenticated')
            return any(True for _ in participants)
        except Exception:
            return True

    def _emit_config_page_updates(self):
        """Send miner stats and found blocks to the open settings pages."""
        # The miner stats cost one HTTP request per miner, so nothing is asked
        # for while nobody is there to see it.
        if not self.socketio or not self._has_authenticated_clients():
            return
        try:
            config = self.config_manager.get_current_config()
            self._emit_bitaxe_stats(config)
            self._emit_found_blocks(config)
        except Exception as e:
            print(f"⚠️ Error emitting config page updates: {e}")

    def _emit_bitaxe_stats(self, config):
        """Bitaxe stats for all configured miners (with labels)."""
        labels = labelled_addresses(config.get('bitaxe_miner_table'))
        if not (labels and config.get('bitaxe_enabled', True) and config.get('show_bitaxe_block', True)):
            return

        miners = {}
        for ip, label in labels.items():
            previous = self._last_emitted_bitaxe.get(ip, {})
            stats = {'best_diff': 0, 'online': False}
            try:
                info = self.image_renderer.bitaxe_api.get_miner_info(ip)
                stats = {key: info.get(key, default) for key, default in stats.items()}
                self._last_emitted_bitaxe[ip] = stats
            except Exception:
                previous = {}
            miners[ip] = {
                **stats,
                'label': label or ip,
                'prev_best_diff': previous.get('best_diff', 0),
                'prev_online': previous.get('online', False),
            }
        bitaxe_cache = self._precache.get('bitaxe_data') or {}
        self._tell_signed_in('bitaxe_stats_updated', {
            'miners': miners,
            'hashrate_ths': bitaxe_cache.get('total_hashrate_ths', 0),
            'valid_blocks': bitaxe_cache.get('valid_blocks', 0),
        })

    def _emit_found_blocks(self, config):
        """Found blocks for all configured addresses (with labels)."""
        labels = labelled_addresses(config.get('block_reward_addresses_table'))
        if not labels or not self.block_monitor:
            return
        blocks = {}
        for address, label in labels.items():
            count = self.block_monitor.get_coinbase_count(address)
            blocks[address] = {
                'count': count,
                'prev_count': self._last_emitted_blocks.get(address, 0),
                'label': label or f'{address[:12]}...',
            }
            self._last_emitted_blocks[address] = count
        self._tell_signed_in('found_blocks_updated', {'blocks': blocks})

    def on_new_block_notification(self, block_height, block_hash):
        """Tell web clients about a new block at once, and send the details after."""
        try:
            self._notify_block_subscribers(block_height, block_hash, {
                'timestamp': int(time.time()),
                'pool_name': 'Loading...',
                'total_reward_btc': 3.125,
                'total_fees_btc': 0,
                'subsidy_btc': 3.125,
                'median_fee_sat_vb': 0
            })
            with contextlib.suppress(Exception):
                self._emit_countdown(block_height)
            if self.block_notification_subscribers:
                threading.Thread(target=self._send_block_details,
                                 args=(block_height, block_hash), daemon=True).start()
        except Exception as e:
            print(f"⚠️ Error sending new block notification: {e}")
            traceback.print_exc()

    def _notify_block_subscribers(self, block_height, block_hash, details):
        subscribers = self.block_notification_subscribers.copy()
        notification = {
            'block_height': block_height,
            'block_hash': self._format_block_hash_for_display(block_hash),
            'block_hash_full': block_hash,
            **details,
        }
        for client_id in subscribers:
            self.socketio.emit('new_block_notification', notification, room=client_id)
        if subscribers:
            print(f"📡 Block notification sent to {len(subscribers)} clients")

    def _emit_countdown(self, block_height):
        """Send the supply and halving figures of the settings page previews."""
        supply = ImageRenderer._compute_supply_stats(block_height)
        halving = ImageRenderer._compute_halving_stats(block_height, self._precache.get('network_data'))
        date = halving.get('estimated_date')
        self._tell_signed_in('countdown_updated', {
            'countdown': {
                'remaining_btc': round(supply['remaining_btc'], 2),
                'pct_mined': supply['pct_mined'],
                'block_height': int(block_height),
            },
            'halving': {
                'days_remaining': halving['days_remaining'],
                'hours_remaining': halving['hours_remaining'],
                'estimated_date': date.isoformat() if date else None,
            },
        })

    def _send_block_details(self, block_height, block_hash):
        """Look up pool, reward and fees of a block for the subscribed clients."""
        try:
            block = self.mempool_api.get_json(f"/v1/block/{block_hash}")
            extras = block.get('extras', {})
            fees = extras.get('totalFees', 0)
            reward = extras.get('reward', 3.125 * _SATS_PER_BTC + fees)  # subsidy and fees together
            self._notify_block_subscribers(block_height, block_hash, {
                'timestamp': block.get('timestamp', int(time.time())),
                'pool_name': extras.get('pool', {}).get('name', 'Unknown'),
                'total_reward_btc': reward / _SATS_PER_BTC,
                'total_fees_btc': fees / _SATS_PER_BTC,
                'subsidy_btc': (reward - fees) / _SATS_PER_BTC,
                'median_fee_sat_vb': extras.get('medianFee', 0),
                'enriched': True
            })
        except Exception as e:
            print(f"⚠️ Failed to enrich notification: {e}")

    @staticmethod
    def _format_block_hash_for_display(block_hash):
        """First and last 8 characters in pairs, like "00 00 00 00 ... ea 1f 0c 9b"."""
        if len(block_hash) < 16:
            return block_hash
        head, tail = (' '.join(part[i:i + 2] for i in range(0, 8, 2))
                      for part in (block_hash[:8], block_hash[-8:]))
        return f"{head} ... {tail}"
