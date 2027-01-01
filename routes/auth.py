"""Login, logout, session checks, admin users and the donation webhook.
"""

from flask import jsonify
from flask import redirect
from flask import request
from flask import session
from managers.auth_manager import require_not_locked
from managers.auth_manager import require_rate_limit
from utils.errors import safe_error
from utils.route_group import RouteGroup, guarded, signed_in
import hmac
import traceback

routes = RouteGroup()
register = routes.register


@routes.route('/api/login', methods=['POST'])
@guarded(lambda app: require_rate_limit(app.auth_manager),
         lambda app: require_not_locked(app.auth_manager))
def login(self):
    """Handle login requests."""

    try:
        try:
            data = request.json
        except Exception:
            return jsonify({'success': False, 'message': 'Invalid JSON in request'}), 400
        username = data.get('username', '')
        password = data.get('password', '')
        if len(password) > 128:
            return jsonify({'success': False, 'message': 'Password too long (max 128 characters)'}), 400

        try:
            signed_in_now = self.auth_manager.login(username, password)
        except Exception as e:
            return jsonify({'success': False, 'message': safe_error(e, 'Authentication error')}), 500

        if signed_in_now:
            # With a public dashboard, signing in is only for the config page.
            target = '/config' if self.config.get('public_dashboard', False) else '/'
            response = jsonify({'success': True, 'message': 'Login successful', 'redirect': target})
            response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
            # Force session to be saved
            session.modified = True
            return response

        # A sealed store that could not be opened leaves admin_users
        # empty, so every password is wrong and the generic message
        # sends the operator hunting for a typo that does not exist.
        # Name the real cause: the unlock retry runs in the background,
        # so this resolves itself once the Tang server answers.
        if not getattr(self.config_manager, '_sensitive_loaded', True):
            return jsonify({
                'success': False,
                'message': self.translations.get(
                    'login_sealed_store',
                    'Configuration is sealed — the Tang server cannot be '
                    'reached, so credentials cannot be verified. '
                    'Retrying in the background.')
            }), 503
        return jsonify({
            'success': False,
            'message': self.translations.get('login_failed', 'Invalid credentials')
        }), 401

    except Exception as e:
        traceback.print_exc()
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/logout', methods=['POST'])
def logout(self):
    """Handle logout requests."""
    public_dashboard = self.config.get('public_dashboard', False)
    self.auth_manager.logout()
    return jsonify({
        'success': True,
        'message': 'Logout successful',
        'public_dashboard': public_dashboard
    })


# Two paths, one handler. /logout is the readable one and is what a LAN
# device uses; it is also the path an authenticating reverse proxy is most
# likely to claim for its own sign-out - traefik-oidc-auth takes it by
# default - and a claimed path never reaches this application, so the
# session it was asked to end stays open. /api/logout-redirect exists to be
# boring: everything under /api already has to pass through untouched for
# the settings page to work at all, so it is the one namespace that can be
# relied on. The front end navigates to that one.
@routes.route('/logout', methods=['GET'])
@routes.route('/api/logout-redirect', methods=['GET'])
def logout_redirect(self):
    """Server-side logout: clears session and redirects atomically.
    Avoids mobile browser race where fetch() Set-Cookie isn't applied
    before the subsequent client-side window.location navigation."""
    public_dashboard = self.config.get('public_dashboard', False)
    self.auth_manager.logout()
    resp = redirect('/' if public_dashboard else '/login')
    resp.headers['Cache-Control'] = 'no-store, private'
    return resp


@routes.route('/api/auth-check', methods=['GET'])
def auth_check(self):
    """Lightweight session validity check (no redirect) used by bfcache restore."""
    return jsonify({'authenticated': self.auth_manager.is_authenticated()})


# User management endpoints
@routes.route('/api/users', methods=['GET'])
@signed_in
def list_users(self):
    try:
        users = self.auth_manager.password_manager.list_users()
        return jsonify({'success': True, 'users': users})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 500


@routes.route('/api/users', methods=['POST'])
@signed_in
def create_user(self):
    try:
        data = request.json or {}
        username = (data.get('username') or '').strip()
        password = data.get('password', '')
        if not username:
            return jsonify({'success': False, 'message': 'Username is required'}), 400
        if len(password) < 8:
            return jsonify({'success': False, 'message': 'Password must be at least 8 characters'}), 400
        if self.auth_manager.password_manager.create_user(username, password):
            return jsonify({'success': True})
        return jsonify({'success': False, 'message': 'Failed to create user'}), 500
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 400


@routes.route('/api/users/<username>/password', methods=['POST'])
@signed_in
def change_user_password(self, username):
    try:
        data = request.json or {}
        password = data.get('password', '')
        if len(password) < 8:
            return jsonify({'success': False, 'message': 'Password must be at least 8 characters'}), 400
        if len(password) > 128:
            return jsonify({'success': False, 'message': 'Password too long (max 128 characters)'}), 400
        users = self.auth_manager.password_manager.list_users()
        if username not in users:
            return jsonify({'success': False, 'message': 'User not found'}), 404
        if self.auth_manager.password_manager.create_user(username, password):
            return jsonify({'success': True})
        return jsonify({'success': False, 'message': 'Failed to update password'}), 500
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 400


@routes.route('/api/users/<username>/rename', methods=['POST'])
@signed_in
def rename_user(self, username):
    try:
        data = request.json or {}
        new_username = (data.get('new_username') or '').strip()
        if not new_username:
            return jsonify({'success': False, 'message': 'New username is required'}), 400
        users_dict = self.auth_manager.password_manager._get_users()
        if username not in users_dict:
            return jsonify({'success': False, 'message': 'User not found'}), 404
        if new_username in users_dict and new_username != username:
            return jsonify({'success': False, 'message': 'Username already taken'}), 409
        with self.config_manager.config_lock:
            u = dict(self.config_manager.config.get('admin_users') or {})
            u[new_username] = u.pop(username)
            self.config_manager.config['admin_users'] = u
        self.config_manager.save_config()
        # Renaming yourself would otherwise leave the session pointing at a
        # user that no longer exists, and every later call naming it - a
        # password change, say - would answer 404.
        if session.get('username') == username:
            session['username'] = new_username
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 400


@routes.route('/api/users/<username>', methods=['DELETE'])
@signed_in
def delete_user(self, username):
    try:
        users = self.auth_manager.password_manager.list_users()
        if username not in users:
            return jsonify({'success': False, 'message': 'User not found'}), 404
        if len(users) <= 1:
            return jsonify({'success': False, 'message': 'Cannot delete the last user'}), 400
        with self.config_manager.config_lock:
            u = dict(self.config_manager.config.get('admin_users') or {})
            u.pop(username, None)
            self.config_manager.config['admin_users'] = u
        self.config_manager.save_config()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'message': safe_error(e)}), 400


# Lightning Donation Webhook
@routes.route('/api/donation-webhook/<webhook_token>', methods=['POST'])
def donation_webhook(self, webhook_token):
    """Receive LNbits payment webhook and broadcast donation to connected clients.
    The URL must include the per-installation secret token (shown in Settings > Lightning Donations).
    """
    expected = self.config_manager.get('donation_webhook_token', '')
    # compare_digest: the token is the whole authentication for this route,
    # so it should not leak its prefix through how long the check takes.
    if not expected or not hmac.compare_digest(str(webhook_token), str(expected)):
        return jsonify({'success': False}), 403
    # force=True parses JSON regardless of Content-Type header, which LNbits sometimes omits.
    data = request.get_json(force=True, silent=True) or {}
    self._process_donation_payload(data)
    return jsonify({'success': True}), 200


@routes.route('/api/donation-webhook', methods=['POST'])
def donation_webhook_legacy(self):
    """Reject calls to the old tokenless webhook URL with a helpful message."""
    return jsonify({
        'success': False,
        'message': 'Webhook URL must include the security token. '
                   'Update your LNbits webhook URL — open Settings > Lightning Donations to copy the correct URL.'
    }), 410
