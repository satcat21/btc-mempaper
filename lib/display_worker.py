"""
Persistent e-paper display worker process.

Stays alive between display operations so the Python interpreter, Waveshare
drivers and GPIO libraries are only initialised once, saving ~10s per block.

Protocol (newline-delimited JSON over stdin/stdout):
  Startup:   worker writes {"status": "ready"}
  Command:   caller writes {"image_path": "cache/current_eink.png"}
             optionally with {"full_clear": true} to re-initialise the panel
             with a blanking pass before drawing
  Result:    worker writes {"success": true}  or  {"success": false, "error": "..."}
"""

import atexit
import contextlib
import json
import signal
import sys
import traceback


def _reply(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def _execute(display, line):
    """Carry out one command line and return the reply to it."""
    try:
        command = json.loads(line)
    except json.JSONDecodeError:
        return {"success": False, "error": "invalid_json"}
    image_path = command.get("image_path")
    if not image_path:
        return {"success": False, "error": "no_image_path"}
    try:
        display.display_image(image_path, full_clear=bool(command.get("full_clear")))
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e), "traceback": traceback.format_exc()}


def main():
    # This is where the ~10s cost lives.
    from display.waveshare_display import WaveshareDisplay
    from managers.config_manager import ConfigManager

    config_manager = ConfigManager()
    config_manager.stop_file_watching()  # a changed display config restarts this worker
    display = WaveshareDisplay(config=config_manager.config)

    def cleanup():
        # On a service stop the signal comes from systemd and from the app. The
        # second one must not interrupt the release of the GPIO lines.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        with contextlib.suppress(Exception):
            display.cleanup()

    atexit.register(cleanup)
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(0))

    _reply({"status": "ready"})
    for line in sys.stdin:
        line = line.strip()
        if line:
            _reply(_execute(display, line))


if __name__ == "__main__":
    main()
