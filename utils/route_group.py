"""Route handlers as module-level functions, bound to the app at startup.

A module declares its handlers with the app object as their first argument:

    routes = RouteGroup()

    @routes.route('/api/things', methods=['GET'])
    @signed_in
    def list_things(self):
        ...

and register(app) adds them all to app.app. The guards need the app's auth
manager, which does not exist at import time, so a guard only marks the handler
and is applied on registration. The order of the two decorators is therefore
irrelevant: a guard above route() protects the handler as well.
"""
from functools import wraps
from managers.auth_manager import require_auth


def guarded(*guards):
    """Mark a handler with guards, outermost first.

    Each guard takes the app and returns a Flask view decorator.
    """
    def mark(handler):
        handler.route_guards = guards + getattr(handler, 'route_guards', ())
        return handler
    return mark


signed_in = guarded(lambda app: require_auth(app.auth_manager))


class RouteGroup:
    """The handlers of one area of the HTTP surface."""

    def __init__(self):
        self._rules = []
        self._hooks = []

    def route(self, rule, **options):
        """Like Flask.route; the function's name is the endpoint."""
        def collect(handler):
            self._rules.append((rule, options, handler))
            return handler
        return collect

    def before_request(self, handler):
        self._hooks.append(('before_request', handler))
        return handler

    def after_request(self, handler):
        self._hooks.append(('after_request', handler))
        return handler

    def register(self, app):
        """Add every handler to app.app, in the order they were declared."""
        for hook, handler in self._hooks:
            getattr(app.app, hook)(_bind(handler, app))
        views = {}
        for rule, options, handler in self._rules:
            view = views.get(handler)
            if view is None:
                view = _bind(handler, app)
                for guard in reversed(getattr(handler, 'route_guards', ())):
                    view = guard(app)(view)
                views[handler] = view
            app.app.add_url_rule(rule, endpoint=handler.__name__, view_func=view, **options)


def _bind(handler, app):
    @wraps(handler)
    def bound(*args, **kwargs):
        return handler(app, *args, **kwargs)
    return bound
