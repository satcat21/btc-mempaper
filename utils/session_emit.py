"""Socket events for the pages of signed-in users."""


def emit_to_sessions(app, event, data):
    """Send an event to every authenticated page, if sockets are running."""
    if app.socketio:
        app.socketio.emit(event, data, room='authenticated')
