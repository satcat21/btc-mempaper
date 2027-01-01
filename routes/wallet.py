"""Wallet balances, block-reward lookups and Bitaxe miner stats.
"""

from flask import jsonify
from flask import request
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
import contextlib
import os
import traceback

routes = RouteGroup()
register = routes.register


def _requested_addresses(request_data):
    """(address strings, None) from a request body, or (None, what is wrong)."""
    if not request_data or 'addresses' not in request_data:
        return None, 'No addresses provided'
    addresses = request_data['addresses']
    if not isinstance(addresses, list):
        return None, 'Addresses must be a list'
    return [a['address'] if isinstance(a, dict) else a for a in addresses
            if isinstance(a, str) or (isinstance(a, dict) and 'address' in a)], None


@routes.route('/api/wallet_balance', methods=['POST'])
@signed_in
def refresh_wallet_balances(self):
    """Refresh wallet balances for the provided addresses."""
    try:
        address_list, problem = _requested_addresses(request.json)
        if problem:
            return jsonify({'success': False, 'message': problem}), 400
        if not address_list:
            return jsonify({'success': True, 'balances': []})

        try:
            balances = []
            for address in address_list:
                address = address.strip()
                if not address:
                    balances.append(0.0)
                    continue

                try:
                    if address.startswith(('xpub', 'zpub', 'ypub')):
                        balance = self.image_renderer.wallet_api.get_xpub_balance(address)
                    else:
                        balance = self.image_renderer.wallet_api.get_address_balance(address)

                    balances.append(balance)

                except Exception as addr_error:
                    print(f"Error fetching balance for {address}: {addr_error}")
                    balances.append(0.0)

            # Emit WebSocket event with updated cache after manual refresh
            cached_wallet_data = self.image_renderer.wallet_api.get_cached_wallet_balances()
            if hasattr(self, 'socketio') and self.socketio and cached_wallet_data:
                self.socketio.emit('wallet_balance_updated', cached_wallet_data, room='authenticated')
                print("📡 [MANUAL] Balance update broadcasted via WebSocket")

            return jsonify({
                'success': True,
                'balances': balances
            })

        except Exception as wallet_error:
            print(f"Wallet balance API error: {wallet_error}")
            return jsonify({
                'success': True,
                'balances': [0.0] * len(address_list),
                'warning': 'Could not fetch live balances, showing cached/zero values'
            })

    except Exception as e:
        print(f"Error in refresh_wallet_balances: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/wallet_balance_cached', methods=['POST'])
@signed_in
def get_cached_wallet_balances(self):
    """Get cached wallet balances for the provided addresses."""
    try:
        address_list, problem = _requested_addresses(request.json)
        if problem:
            return jsonify({'success': False, 'message': problem}), 400
        if not address_list:
            return jsonify({'success': True, 'balances': []})

        cached = self.image_renderer.wallet_api.get_cached_wallet_balances() or {}
        known = {}
        for entry in [*cached.get('xpubs', []), *cached.get('addresses', [])]:
            known.setdefault(entry.get('xpub') or entry.get('address'), entry.get('balance_btc', 0.0))
        balances = [known.get(address.strip(), 0.0) for address in address_list]

        return jsonify({
            'success': True,
            'balances': balances,
            'cached': True
        })

    except Exception as e:
        print(f"Error in get_cached_wallet_balances: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/wallet/rescan', methods=['POST'])
@signed_in
def rescan_wallet_balances(self):
    """
    Re-scan the watched balances, ignoring every cache that would answer.

    Distinct from clearing the wallet data, which also deletes the
    configured keys: this keeps the configuration and only discards what
    was remembered about it.
    """
    try:
        if self.start_wallet_rescan():
            return jsonify({'success': True, 'started': True})
        # A scan is already running, or there is no wallet API to scan
        # with. Either way a fresh figure is not on its way, and the page
        # should not show a spinner waiting for one.
        return jsonify({
            'success': False,
            'started': False,
            'message': 'A wallet scan is already running'
        }), 409
    except Exception as e:
        print(f"Error starting wallet re-scan: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/clear_wallet_cache', methods=['POST'])
@signed_in
def clear_wallet_cache(self):
    """Clear all cached wallet data (balances, derivation, addresses)."""
    try:
        # What is in memory goes first: it would be written back to the files.
        api = getattr(self.image_renderer, 'wallet_api', None)
        removed = api.clear_caches() if api is not None else []
        for cache_file in ('cache/wallet_balances.json',
                           'cache/async_wallet_address_cache.sensitive.json'):
            if os.path.exists(cache_file):
                with contextlib.suppress(OSError):
                    os.remove(cache_file)
                    removed.append(cache_file)
        print(f"🧹 Wallet cache cleared: {', '.join(removed) if removed else 'no files found'}")
        return jsonify({'success': True, 'cleared': removed})
    except Exception as e:
        print(f"Error clearing wallet cache: {e}")
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/block-rewards/<address>/found-blocks', methods=['GET'])
@signed_in
def get_found_blocks_count(self, address):
    """Get the number of found blocks for a specific Bitcoin address."""
    try:
        table = self.config_manager.get_current_config().get("block_reward_addresses_table", [])
        monitored = any(isinstance(entry, dict) and entry.get("address") == address for entry in table)
        monitor = getattr(self, 'block_monitor', None)
        return jsonify({
            'success': True,
            'address': address,
            'found_blocks': monitor.get_coinbase_count(address) if monitor and monitored else 0
        })
    except Exception as e:
        print(f"Error in get_found_blocks_count: {e}")
        traceback.print_exc()
        return jsonify({'success': False, 'message': safe_error(e)}), 500
