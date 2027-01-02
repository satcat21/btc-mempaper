#!/usr/bin/env python3
"""
Gunicorn configuration for mempaper Bitcoin Dashboard

Production-ready settings for running the mempaper application
with Gunicorn WSGI server on Raspberry Pi Zero WH.
"""

import os
import time

try:
    from utils.privacy_utils import BitcoinPrivacyMasker
    PRIVACY_UTILS_AVAILABLE = True
except ImportError:
    PRIVACY_UTILS_AVAILABLE = False
    print("⚠️ Privacy utils not available - Bitcoin addresses will not be masked in logs")

bind = "0.0.0.0:5000"
backlog = 2048

# Sized for a Raspberry Pi Zero WH: one core and 512 MB of RAM.
workers = 1
worker_class = "geventwebsocket.gunicorn.workers.GeventWebSocketWorker"
worker_connections = 100
# Seconds without a heartbeat before the worker counts as hung and is replaced.
# This is not a request timeout: the heartbeat runs beside the requests, so a
# wallet scan may take as long as it likes provided it yields, which the address
# derivation does (see _breathe in lib/address_derivation.py). Only a single
# computation that never yields for this long trips it.
timeout = 180
keepalive = 2

# max_requests and the limit_request_* settings are left out on purpose: requests
# are served by gevent's pywsgi server, which reads none of them. It applies its
# own limits to the request line and headers, and Flask's MAX_CONTENT_LENGTH
# covers the body.

loglevel = "error"
errorlog = "-"  # stderr
accesslog = None

proc_name = "mempaper"

# In RAM, which spares the SD card.
worker_tmp_dir = "/dev/shm"
tmp_upload_dir = "/dev/shm"

preload_app = False  # the preloaded copy would take memory of its own
graceful_timeout = 5  # Quick shutdown — WebSocket clients reconnect automatically

reload = False  # only for development


def pre_request(worker, req):
    """Mask Bitcoin addresses in request URLs for logging."""
    if PRIVACY_UTILS_AVAILABLE and hasattr(req, 'uri') and req.uri:
        req.masked_uri = BitcoinPrivacyMasker.mask_url(req.uri)
    else:
        req.masked_uri = getattr(req, 'uri', 'unknown')


# How long a worker may take to start. Nothing sends heartbeats until the app is
# loaded, and on a Pi Zero that can outlast the timeout above.
BOOT_SECONDS = 600


def post_fork(server, worker):
    """Give the worker BOOT_SECONDS to start by dating its first heartbeat ahead."""
    beat = time.monotonic() + max(0, BOOT_SECONDS - timeout)
    os.utime(worker.tmp.fileno(), (beat, beat))


def on_starting(server):
    """Called when the server starts."""
    if PRIVACY_UTILS_AVAILABLE:
        server.log.info("Bitcoin address privacy masking enabled")
