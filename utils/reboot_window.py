"""When unattended-upgrades reboots the device, and the time to stay clear of it."""
import glob
import re


def read_reboot_time():
    """Parse the unattended-upgrades auto-reboot time from all apt conf.d files.
    Returns (hour, minute) tuple or None if auto-reboot is not configured."""
    for path in sorted(glob.glob('/etc/apt/apt.conf.d/*')):
        try:
            with open(path) as f:
                content = f.read()
            if 'Automatic-Reboot-Time' not in content:
                continue
            if m := re.search(
                r'^(?!\s*//).*Automatic-Reboot-Time\s+"(\d{1,2}):(\d{2})"',
                content,
                re.MULTILINE,
            ):
                return int(m.group(1)), int(m.group(2))
        except Exception:
            continue
    return None


def in_reboot_window(h, m, reboot_hm, before_minutes=120, after_minutes=15):
    """Return True if time h:m falls in the blocked window around reboot_hm.
    Blocks [reboot - before_minutes, reboot + after_minutes) to avoid both
    interrupting a running update and scheduling during the post-reboot boot phase."""
    if reboot_hm is None:
        return False
    rh, rm = reboot_hm
    candidate   = h * 60 + m
    reboot      = rh * 60 + rm
    block_start = (reboot - before_minutes) % (24 * 60)
    block_end   = (reboot + after_minutes)  % (24 * 60)
    if block_start <= block_end:
        return block_start <= candidate < block_end
    else:  # window wraps midnight
        return candidate >= block_start or candidate < block_end
