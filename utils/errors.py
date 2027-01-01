"""What a failed request tells the browser."""
import traceback


def safe_error(exc, context=''):
    """Log an exception server-side and hand the client a generic message.

    Returning str(exc) straight to the browser put filesystem paths, internal
    hostnames and library internals into the config UI. The detail is more
    useful in the journal anyway, where it is not readable by whoever happens
    to hold a session - so it is logged in full and only the generic string
    crosses the wire.
    """
    print(f"❌ {context or 'Request failed'}: {exc}")
    traceback.print_exc()
    return 'Internal error - check the server log for details'
