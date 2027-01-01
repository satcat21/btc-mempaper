"""Restarting the mempaper service from inside it."""
import subprocess
import time


def restart_now():
    """Ask systemd for a restart of mempaper.service. Raises if sudo cannot run."""
    subprocess.run(['sudo', 'systemctl', 'restart', 'mempaper.service'], timeout=30)


def restart_service():
    """Restart mempaper.service, after a moment for pending replies to go out."""
    time.sleep(2)
    try:
        restart_now()
    except Exception as e:
        print(f"Service restart failed: {e}")
