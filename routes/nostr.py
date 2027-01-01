"""Nostr posts: the prepared pool, card previews, avatars, profile lookup and
the fetch status.
"""

from flask import Response
from flask import jsonify
from flask import request
from flask import send_file
import os
import re

from lib import nostr_images
from utils.errors import safe_error
from utils.route_group import RouteGroup, signed_in

routes = RouteGroup()
register = routes.register


@routes.route('/api/nostr-pool', methods=['GET'])
@signed_in
def get_nostr_pool(self):
    """Posts ready to show, in the order they would be picked."""
    try:
        return jsonify(nostr_images.get_store().overview(config=self.config))
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/nostr-card/<key>', methods=['GET'])
@signed_in
def get_nostr_card(self, key):
    """A post rendered as it would appear on the panel.

    theme and style (card or image) come from the request, not the
    config, so the page can preview the switches before they are saved.
    """
    if not re.fullmatch(r'[0-9a-f]{16}', key):
        return 'Not found', 404
    theme = request.args.get('theme', '')
    if theme not in ('light', 'dark'):
        theme = nostr_images.card_theme(self.config)
    style = request.args.get('style', '')
    image_only = {'image': True, 'card': False}.get(style)
    width = request.args.get('w', type=int)
    width = max(100, min(width, 1000)) if width else None
    try:
        data = nostr_images.get_store().preview_jpeg(key, theme, width, config=self.config,
                                                      image_only=image_only)
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500
    if data is None:
        return 'Not found', 404
    # Kept by the browser for a while: the page reloads the list every
    # minute, and each card fetched again would be rendered again.
    return Response(data, mimetype='image/jpeg',
                    headers={'Cache-Control': 'private, max-age=300'})


@routes.route('/api/nostr-dismiss/<key>', methods=['POST'])
@signed_in
def dismiss_nostr_post(self, key):
    """Take one post out of the pool; it is not fetched again."""
    if not re.fullmatch(r'[0-9a-f]{16}', key):
        return jsonify({'success': False, 'message': 'Not found'}), 404
    if not nostr_images.get_store().dismiss(key):
        return jsonify({'success': False, 'message': 'Not found'}), 404
    return jsonify({'success': True})


@routes.route('/api/nostr-avatar/<pubkey>', methods=['GET'])
def serve_nostr_avatar(self, pubkey):
    """The stored copy of an account's profile picture."""
    # No session refresh: a Set-Cookie would stop the browser caching it.
    if not self.auth_manager.is_authenticated():
        return jsonify({'error': 'Authentication required'}), 401
    # avatar_file() checks the key and keeps the path inside the
    # avatar folder.
    path = nostr_images.avatar_file(pubkey)
    if not path or not os.path.isfile(path):
        return 'Not found', 404
    etag = f'"{int(os.stat(path).st_mtime)}"'
    headers = {'ETag': etag, 'Cache-Control': 'private, max-age=3600'}
    if request.headers.get('If-None-Match') == etag:
        return Response(status=304, headers=headers)
    response = send_file(os.path.abspath(path), mimetype='image/jpeg')
    response.headers.update(headers)
    return response


@routes.route('/api/nostr-profile', methods=['GET'])
@signed_in
def get_nostr_profile(self):
    """Name, avatar and posts in the pool for one npub, as it is typed in."""
    pubkey = nostr_images.parse_pubkey(request.args.get('key', ''))
    if not pubkey:
        return jsonify({'success': False, 'message': 'Not a valid npub'}), 400
    try:
        store = nostr_images.get_store()
        profile = store.resolve_profile(pubkey, self.config)
        profile.update(success=True, pubkey=pubkey,
                       count=store.overview()['counts'].get(pubkey, 0))
        return jsonify(profile)
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/nostr-profiles', methods=['POST'])
@signed_in
def get_nostr_profiles(self):
    """Names, avatars and pool counts of the whole account list at once.

    One request instead of one per row: with hundreds of accounts the
    browser queued them, and slow lookups held up the newest rows for
    good. Answered from what is stored; missing names are looked up in the
    background, and 'pending' tells the page to ask again shortly.
    """
    data = request.get_json(silent=True) or {}
    keys = data.get('keys')
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        return jsonify({'success': False, 'message': 'keys must be a list of npubs'}), 400
    try:
        store = nostr_images.get_store()
        by_key = {k: nostr_images.parse_pubkey(k) for k in keys[:2000]}
        pubkeys = list(dict.fromkeys(pk for pk in by_key.values() if pk))
        found, pending = store.profiles_for(pubkeys, self.config)
        counts = store.overview()['counts']
        results = {}
        for key, pk in by_key.items():
            if pk:
                results[key] = {**found[pk], 'pubkey': pk, 'count': counts.get(pk, 0)}
        return jsonify({'success': True, 'profiles': results, 'pending': pending})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/nostr-follows', methods=['GET'])
@signed_in
def get_nostr_follows(self):
    """The accounts an npub follows, from its contact list, with names."""
    pubkey = nostr_images.parse_pubkey(request.args.get('key', ''))
    if not pubkey:
        return jsonify({'success': False, 'message': 'Not a valid npub'}), 400
    try:
        follows, error = nostr_images.get_store().follows_of(pubkey, self.config)
        if error:
            return jsonify({'success': False, 'message': error}), 404
        return jsonify({'success': True, 'follows': follows})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/nostr-status', methods=['GET'])
@signed_in
def get_nostr_status(self):
    """Last fetch result and the size of the pool."""
    store = nostr_images.get_store()
    status = dict(store.status)
    status['errors'] = status.get('errors', [])[:50]
    from lib.nostr_live import get_live
    return jsonify({'status': status, 'total': len(store.overview()['posts']),
                    'live': get_live().status() if self.config.get('nostr_live', True) else None})
