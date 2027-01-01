"""Live figures for the preview cards of the config page.

Each card is worked out on its own, so one that fails leaves the others intact.
"""

import time

from lib.image_renderer import CURRENCY_SYMBOLS, ImageRenderer


def preview_data(app, price_currency=None, wallet_currency=None):
    """The payload of every preview card. The currencies override the saved ones."""
    config = app.config_manager.get_current_config()
    price_data = app._precache.get('price_data') or {}
    # Holds every currency, so showing another one costs no API call.
    prices = (app._precache.get('all_prices') or price_data.get('all_prices')
              or app.image_renderer.btc_price_api.get_all_prices() or {})
    price = _price(price_data, prices, price_currency)
    network = _quietly(_network_data, app) or {}
    height = _quietly(_block_height, app)
    return {
        'price': price,
        'bitaxe': _bitaxe(app, config),
        'wallet': _quietly(_wallet, app, config, prices, price, wallet_currency),
        'donation': _quietly(_donation, app),
        'countdown': _quietly(_countdown, height),
        'halving': _quietly(_halving, height, network),
        # An error marker means that the hashrate lookup failed. The difficulty
        # figures come from another call and can be there regardless.
        'network': None if not network or network.get('error') else {
            'hashrate': network.get('currentHashrate', 0),
            'difficulty': network.get('currentDifficulty', 0),
        },
        'difficulty': _difficulty(network),
        'block_hash': app.current_block_hash,
    }


def _quietly(build, *args):
    """What a card's function returns, or None if it fails."""
    try:
        return build(*args)
    except Exception:
        return None


def _symbol(currency):
    return CURRENCY_SYMBOLS.get(currency, currency)


def _price(price_data, prices, wanted):
    saved = price_data.get('currency', 'USD')
    currency = wanted or saved
    if currency in prices:
        price = prices[currency]
        return {'price': price, 'currency': currency, 'symbol': _symbol(currency),
                'moscow_time': int(100_000_000 / price) if price > 0 else 0}
    if not price_data or price_data.get('error'):
        return None
    return {
        'price': price_data.get('price_in_selected_currency', price_data.get('currency_price', 0)),
        'currency': saved,
        'symbol': _symbol(saved),
        'moscow_time': price_data.get('moscow_time', 0),
    }


def _bitaxe(app, config):
    stats = app._precache.get('bitaxe_data')
    all_offline = bool(stats) and stats.get('miners_total', 0) > 0 and stats.get('miners_online', 0) == 0
    if (not stats or all_offline) and hasattr(app.image_renderer, 'bitaxe_api'):
        fresh = _quietly(app.image_renderer.bitaxe_api.fetch_bitaxe_stats)
        if fresh and not fresh.get('error'):
            stats = fresh
            app._precache['bitaxe_data'] = fresh
            app._precache['bitaxe_last_update'] = time.time()
    if not stats or stats.get('error'):
        return None
    return {
        'hashrate_ths': stats.get('total_hashrate_ths', 0),
        'miners_online': stats.get('miners_online', 0),
        'miners_total': stats.get('miners_total', 0),
        'best_difficulty': stats.get('best_difficulty', 0),
        'valid_blocks': stats.get('valid_blocks', 0),
        'display_mode': config.get('bitaxe_display_mode', 'blocks'),
    }


def _wallet(app, config, prices, price, wanted):
    balances = app.image_renderer.wallet_api.get_cached_wallet_balances()
    if not balances:
        return None
    total = balances.get('total_btc', 0)
    currency = wanted or config.get('wallet_balance_currency', 'EUR')
    rate = prices.get(currency) or None
    if rate is None and price and price['currency'] == currency:
        rate = price['price']
    return {
        'total_btc': total,
        'fiat_value': None if rate is None else total * rate,
        'currency': currency,
        'symbol': _symbol(currency),
        'has_wallets': bool(config.get('wallet_balance_addresses_with_comments')),
    }


def _donation(app):
    """The latest, largest and active donation, so that the preview can switch."""
    def card(donation, mode):
        if not donation or not donation.get('amount_sats'):
            return None
        amount, timestamp = donation['amount_sats'], donation.get('timestamp', '')
        return {
            'amount_sats': amount,
            'message': donation.get('message', ''),
            'timestamp': timestamp,
            'header_text': app.image_renderer._build_donation_header_text(amount, timestamp, mode=mode),
        }

    active = app._get_active_donation()
    cards = {
        'latest': card(app._latest_donation, 'latest'),
        'highest': card(app._highest_donation, 'highest'),
        'auto': card(active, active.get('_effective_mode', 'latest') if active else 'latest'),
    }
    return cards if any(cards.values()) else None


def _network_data(app):
    """Network stats from the precache, or fetched if it has none.

    A failed hashrate lookup still carries the block pace, so it is returned
    but never cached.
    """
    cached = app._precache.get('network_data')
    if cached and not cached.get('error'):
        return cached
    fresh = app.mempool_api.get_network_stats()
    if fresh and not fresh.get('error'):
        app._precache['network_data'] = fresh
        app._precache['network_last_update'] = time.time()
    return fresh or cached


def _difficulty(network):
    remaining, change = network.get('epochRemainingBlocks'), network.get('difficultyChange')
    if remaining is None and change is None:
        return None
    return {'remaining_blocks': remaining, 'change_percent': change}


def _block_height(app):
    """The current height, looked up if the app has none yet.

    That is so right after a reboot, or while Wi-Fi was not back yet. Without
    the lookup the cards would stay empty until the next block arrives.
    """
    if app.current_block_height:
        return app.current_block_height
    info = app.mempool_api.get_current_block_info()
    return info.get('block_height') if info else None


def _countdown(height):
    if not height:
        return None
    supply = ImageRenderer._compute_supply_stats(height)
    return {'remaining_btc': round(supply['remaining_btc'], 2),
            'pct_mined': supply['pct_mined'],
            'block_height': int(height)}


def _halving(height, network):
    if not height:
        return None
    halving = ImageRenderer._compute_halving_stats(height, network or None)
    estimated = halving.get('estimated_date')
    return {'days_remaining': halving['days_remaining'],
            'hours_remaining': halving['hours_remaining'],
            'estimated_date': estimated.isoformat() if estimated else None}
