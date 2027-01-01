"""Mempool validation, session status, and reading/writing configuration.
"""

from utils.translations import translations
from flask import jsonify
from flask import request
from flask import session
from utils.technical_config import MEMPOOL_ONION_PRESETS
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in
from utils.reboot_window import read_reboot_time
import threading
import traceback

routes = RouteGroup()
register = routes.register


def _with_live_height(self, payload):
    """Stamp the confirmed tip onto a preview-scale payload.

    The renderer derives its height from the block-fee cache, which is
    populated as a side effect of drawing and is empty until something has
    been drawn - so a page opened soon after a restart got no height and the
    panel fell back to a hardcoded sample. The app already tracks the tip the
    websocket reported, and that is the number the preview is meant to show:
    the digit count is the whole geometry being previewed, and a stand-in
    cannot be told apart from the real thing.

    Live blocks after page load arrive on countdown_updated, which already
    carries block_height; this only has to be right for the first paint.
    """
    try:
        height = getattr(self, 'current_block_height', None)
        if height is not None and isinstance(payload, dict):
            payload['block_height'] = int(height)
    except (TypeError, ValueError):
        pass
    return payload


@routes.route('/api/tang/validate', methods=['GET'])
@signed_in
def validate_tang_connection(self):
    """Check the Tang link end to end and return per-step status.

    Accepts url and thumbprint as query parameters so the config page can
    test what is currently typed into the form, before it is saved.
    """
    from managers.tang_manager import TangManager
    from flask import request as _request

    url = _request.args.get('url')
    thumbprint = _request.args.get('thumbprint')
    manager = TangManager(self.config_manager)
    try:
        checks = manager.check(url=url, thumbprint=thumbprint)
    except Exception as e:
        # check() reports its own per-step failures, so reaching here means
        # something unexpected broke. The operator gets the "Open Log"
        # button in this dialog, which is where the detail belongs.
        checks = [{'name': 'Tang check', 'ok': False,
                   'error': safe_error(e, 'Tang check failed')}]

    # Translate here rather than in TangManager, which has no business
    # knowing what language a browser asked in. Row identity travels as
    # 'key' and failure identity as 'code', so both can be looked up without
    # matching on English text - and the English already in the entry is the
    # fallback for a language that has no wording yet.
    _t = translations.get(self.config.get('language', 'en'), translations['en'])
    for check in checks:
        key = check.get('key')
        if key:
            check['name'] = _t.get(f'tang_check_{key}', check['name'])
        code = check.get('code')
        if code:
            check['error'] = _t.get(f'tang_err_{code}', check.get('error', ''))

    # Offer the value the operator needs when nothing is pinned yet, so the
    # page can fill it in rather than making them copy it off the server.
    suggested = ''
    for check in checks:
        if check.get('key') == 'advertisement_valid' and check.get('detail'):
            suggested = check['detail']
    return jsonify({'checks': checks, 'suggested_thumbprint': suggested})


@routes.route('/api/tang/disable-preview', methods=['GET'])
@signed_in
def preview_tang_disable(self):
    """What turning Tang off would do, so the UI can warn before it does.

    recoverable=false means the server cannot be reached, so the sealed
    data can never be opened again and switching off can only discard it.
    """
    store = getattr(self, 'tang_store', None)
    if store is None:
        return jsonify({'recoverable': True, 'items': [], 'reason': ''})
    try:
        return jsonify(store.disable_preview())
    except Exception as e:
        return jsonify({'recoverable': False, 'items': [],
                        'reason': safe_error(e, 'Tang disable preview failed')}), 500


@routes.route('/api/tang/disable', methods=['POST'])
@signed_in
def disable_tang(self):
    """Turn sealing off.

    Unseals everything when the server answers. Otherwise refuses unless
    discard is explicitly set, which deletes data that cannot be recovered
    - the UI must have confirmed that with the operator first.
    """
    from managers.tang_store import TangLocked
    from flask import request as _request

    store = getattr(self, 'tang_store', None)
    if store is None:
        return jsonify({'error': 'Tang store unavailable'}), 500

    payload = _request.get_json(silent=True) or {}
    discard = bool(payload.get('discard'))
    try:
        result = store.disable(discard=discard)
    except TangLocked as e:
        # 409: the request is valid but conflicts with current state. The
        # UI turns this into the confirmation prompt. The reason carried by
        # the exception can quote clevis, so it goes to the log and the
        # prompt gets the one fact it has to convey.
        print(f"⚠️ Tang disable needs confirmation: {e}")
        return jsonify({
            'error': 'The sealed key cannot be opened right now, so nothing '
                     'can be unsealed. Check the server log for details.',
            'needs_confirmation': True,
        }), 409
    except Exception as e:
        return jsonify({'error': safe_error(e, 'Tang disable failed')}), 500

    try:
        cfg = self.config_manager.get_current_config()
        cfg['tang_enabled'] = False
        self.config_manager.save_config(cfg)
    except Exception as e:
        print(f"⚠️ Tang disabled but config not updated: {e}")

    return jsonify({
        'ok': True,
        'unsealed': len(result['unsealed']),
        'deleted': len(result['deleted']),
    })


@routes.route('/api/tang/discover', methods=['GET'])
@signed_in
def discover_tang_servers(self):
    """Tang servers advertising themselves over mDNS, if any."""
    from managers.tang_manager import TangManager
    try:
        return jsonify({'servers': TangManager(self.config_manager).discover()})
    except Exception as e:
        return jsonify({'servers': [],
                        'error': safe_error(e, 'Tang discovery failed')})


@routes.route('/api/mempool/validate', methods=['GET'])
@signed_in
def validate_mempool_connection(self):
    """Check each mempool API endpoint and return per-check status."""
    from services.mempool_check import MempoolCheck
    check = MempoolCheck(self.config_manager.get_current_config())
    return jsonify({'checks': check.run(), 'ws_url': check.ws_url})


@routes.route('/api/donations', methods=['GET'])
@signed_in
def get_donations(self):
    """Return donation history (most recent first)."""
    return jsonify({
        'donations': self._donation_history,
        'latest': self._latest_donation,
    })


@routes.route('/api/session/status', methods=['GET'])
def session_status(self):
    """Get current session status and remaining time."""
    return jsonify(self.auth_manager.get_session_info())


@routes.route('/api/session/refresh', methods=['POST'])
@signed_in
def session_refresh(self):
    """Refresh the current session to extend its lifetime."""
    if self.auth_manager.refresh_session():
        return jsonify({
            'success': True,
            'message': 'Session refreshed successfully',
            'session_info': self.auth_manager.get_session_info()
        })
    else:
        return jsonify({
            'success': False,
            'message': 'Session could not be refreshed'
        }), 401


def _with_cached_balances(wallet_api, entries):
    """The wallet entries with their last known balance, and the total of all."""
    cached = wallet_api.get_cached_wallet_balances()
    if not cached or 'addresses' not in cached:
        return entries, None
    balances = {row['address']: row['balance_btc'] for row in cached['addresses']}
    balances.update((row['xpub'], row['balance_btc']) for row in cached.get('xpubs', ()))
    return ([{**entry, 'cached_balance': balances.get(entry.get('address'), 0.0)} for entry in entries],
            cached.get('total_btc', 0.0))


def _add_wallets(self, config_data):
    """Put the wallets of the secure configuration, with balances, into a config payload."""
    wallet_api = getattr(self.image_renderer, 'wallet_api', None)
    if not wallet_api or not wallet_api.secure_config_manager:
        return
    entries = (wallet_api.secure_config_manager.load_secure_config() or {}).get(
        'wallet_balance_addresses_with_comments')
    if entries is None:
        return
    config_data['wallet_balance_addresses_with_comments'] = entries
    try:
        entries, total = _with_cached_balances(wallet_api, entries)
    except Exception as e:
        print(f"⚠️ Cached wallet balances unavailable: {safe_error(e)}")
        return
    if total is not None:
        config_data['wallet_balance_addresses_with_comments'] = entries
        config_data['wallet_total_balance'] = total


def _holiday_titles():
    """Holiday titles for the preview widgets: {"MM-DD": {"en": "Title", ...}}."""
    try:
        from lib.btc_holidays import btc_holidays
        return {day: {lang: text['title'] for lang, text in entries[0].items()}
                for day, entries in btc_holidays.items() if entries}
    except Exception:
        return {}


def _block_height_scale(self):
    """The fee color scale: stop tables, rolling median and the slider range.

    With it the block-height preview can color whatever fee the reader drags to
    without a request per step, in any of the three scales.
    """
    return _with_live_height(self, self.image_renderer.block_height_preview_scale())


@routes.route('/api/config', methods=['GET'])
@signed_in
def get_config(self):
    """Get current configuration including secure wallet addresses."""
    try:
        # ?lang= lets the client ask for schema and category labels in a
        # language other than the saved one.
        saved_lang = self.config.get("language", "en")
        labels = (translations.get(request.args.get('lang', saved_lang))
                  or translations.get(saved_lang, translations["en"]))

        config_data = self.config_manager.get_current_config()
        _add_wallets(self, config_data)
        try:
            block_height_scale = _block_height_scale(self)
        except Exception as e:
            print(f"⚠️ Block height preview scale unavailable: {e}")
            block_height_scale = {}

        reboot = read_reboot_time()
        return jsonify({
            'config': config_data,
            'block_height_preview': block_height_scale,
            'schema': self.config_manager.get_config_schema(labels),
            'categories': self.config_manager.get_categories(labels),
            'color_options': self.config_manager.get_color_options(),
            # Offered as dropdown suggestions on the mempool host field
            # when Tor is enabled; the field stays free-text so a
            # self-hosted hidden service can be entered instead.
            'mempool_onion_presets': MEMPOOL_ONION_PRESETS,
            'current_user': session.get('username', ''),
            'btc_holidays': _holiday_titles(),
            'reboot_window': {'hour': reboot[0], 'minute': reboot[1]} if reboot else None,
        })
    except Exception as e:
        print(f"Error in get_config: {e}")
        traceback.print_exc()
        return jsonify({'error': safe_error(e)}), 500


@routes.route('/api/translations/<language>', methods=['GET'])
@signed_in
def get_translations(self, language):
    """Get translations for a specific language."""
    try:
        from utils.translations import translations
        language_translations = translations.get(language, translations["en"])
        return jsonify({
            'success': True,
            'translations': language_translations
        })
    except Exception as e:
        return jsonify({'success': False, 'error': safe_error(e)}), 500


@routes.route('/api/config/block-height-scale', methods=['GET'])
@signed_in
def get_block_height_scale(self):
    """The block-height color scale on its own, for reloading after a block.

    Everything in it is tied to the tip: the fee each tier is at, the height
    the sample draws, and — once a day closes — the medians those fees are
    judged against. The config page holds the payload from whenever it was
    opened, so a page left open overnight previews a fee nobody is paying
    any more. Its own route rather than a slice of /api/config, which
    rebuilds the whole schema and every wallet balance to answer.
    """
    try:
        return jsonify(_block_height_scale(self))
    except Exception as e:
        return jsonify({'error': safe_error(e)}), 500


@routes.route('/api/config/preview-data', methods=['GET'])
@signed_in
def get_config_preview_data(self):
    """Return live data for config-page preview cards (price, bitaxe, wallet)."""
    from services.config_preview import preview_data
    try:
        return jsonify(preview_data(self, request.args.get('price_currency'),
                                    request.args.get('wallet_currency')))
    except Exception as e:
        return jsonify({'error': safe_error(e)}), 500


def _seal_with_tang(self):
    """Seal what is already on disk, after Tang was switched on.

    Switching off is not handled here: that has to unseal or discard, so it goes
    through /api/tang/disable before the config is ever saved.
    """
    try:
        store = getattr(self, 'tang_store', None)
        if store is None:
            return
        outcome = store.enable()
        print(f"🔐 Tang enabled — sealed: {outcome['sealed']}, "
              f"already sealed: {len(outcome['already_sealed'])}")
        for failure in outcome['failed']:
            print(f"⚠️ Could not seal {failure['label']}: {failure['error']}")
    except Exception as e:
        print(f"❌ Tang could not be enabled: {e}")


def _refresh_wallet_after_save(self):
    """Fetch the balances for the saved wallets and push them to the browsers."""
    try:
        wallet_api = self.image_renderer.wallet_api
        before = wallet_api.get_cached_wallet_balances() or {}
        fresh = wallet_api.fetch_wallet_balances(startup_mode=True)
        if not fresh or fresh.get('error'):
            return
        wallet_api.update_cache(fresh)
        if getattr(self, 'socketio', None):
            self.socketio.emit('wallet_balance_updated', {
                **fresh,
                'after_config_save': True,
                'prev_addresses': before.get('addresses', []),
                'prev_xpubs': before.get('xpubs', []),
            }, room='authenticated')
    except Exception as e:
        print(f"⚠️ Background wallet refresh after config save failed: {e}")


def _after_save(self, old_config, new_config, tang_switched_on):
    """What follows a save and would hold up its answer. Runs in the background."""
    try:
        # Before the rest, so that later steps write through the sealed store.
        if tang_switched_on:
            _seal_with_tang(self)
        if old_config:
            self._cleanup_removed_wallet_caches(old_config, new_config)
        # Creates a new ImageRenderer and API clients.
        self._reinitialize_after_config_change(old_config)
        # So that the first emit after a save is not taken for new data.
        self._seed_bitaxe_emission_state()
        # Asks the miners over HTTP.
        self._emit_config_page_updates()
        if new_config.get("show_wallet_balances_block", True):
            _refresh_wallet_after_save(self)
    except Exception as e:
        print(f"⚠️ Post-save background task failed: {e}")


@routes.route('/api/config', methods=['POST'])
@signed_in
def save_config(self):
    """Save configuration changes."""
    try:
        # Refresh session on any authenticated activity
        self.auth_manager.refresh_session()

        old_config = dict(self.config)
        new_config = request.json or {}
        if not isinstance(new_config, dict):
            return jsonify({'success': False, 'message': 'Invalid configuration payload'}), 400

        # Provision the sealed key before the save, not after it. save_config
        # writes the plain half first, which lands tang_enabled=True on disk;
        # the sensitive half that follows would then be refused, because the
        # store reports itself enabled while no key exists yet. Only the key is
        # created here — a save that fails after this point leaves an unused key
        # rather than sealed files that nothing could read.
        tang_switched_on = bool(new_config.get('tang_enabled') and not old_config.get('tang_enabled'))
        store = getattr(self, 'tang_store', None)
        if tang_switched_on and store is not None:
            try:
                if not store.has_sealed_key():
                    store.provision()
                    print("🔐 Tang: sealed key provisioned before saving")
            except Exception as e:
                # Refuse the save rather than persist tang_enabled with no key.
                return jsonify({
                    'success': False,
                    'message': safe_error(e, 'Could not provision the Tang key')
                }), 503

        if not self.config_manager.save_config(new_config):
            return jsonify({'success': False, 'message': 'Failed to save configuration'}), 500

        # Synchronous: it compares with self.config and may update it.
        self._on_config_change(self.config_manager.get_current_config())
        self.config = self.config_manager.get_current_config()
        self.auth_manager.config = self.config
        threading.Thread(target=_after_save, daemon=True,
                         args=(self, old_config, new_config, tang_switched_on)).start()

        answer = {'success': True, 'message': 'Configuration saved successfully',
                  'current_user': session.get('username', '')}
        # A save made while the sealed store is unreachable writes the public
        # settings and leaves the sensitive ones alone. Say which ones did not
        # take, so that the operator does not believe the edit was applied.
        skipped = getattr(self.config_manager, 'last_skipped_sensitive', None)
        if skipped:
            answer.update(partial=True, skipped_sensitive=skipped,
                          message='General settings saved. Encrypted storage is '
                                  'unavailable, so these were left unchanged: '
                                  + ', '.join(skipped))
        return jsonify(answer)
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 400
