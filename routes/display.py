"""Display state."""
from flask import jsonify
from utils.route_group import RouteGroup, signed_in

routes = RouteGroup()
register = routes.register


@routes.route('/api/display/status', methods=['GET'])
@signed_in
def get_display_status(self):
    """Return the display state - enabled, disabled or error - and the last error."""
    state = self._display_state()
    err = self._last_display_error
    if not err and state == 'error':
        # After a restart only the persisted error state knows what failed.
        fault = getattr(self, '_display_fault', None) or {}
        err = {'message': fault.get('message', ''), 'timestamp': fault.get('since')}
    if err:
        return jsonify({
            'success': True,
            'error': err['message'],
            'timestamp': err['timestamp'],
            'display_state': state,
            'display_disabled': not self.e_ink_enabled,
        })
    return jsonify({'success': True, 'error': None, 'display_state': state,
                    'display_disabled': not self.e_ink_enabled})
