"""The persistent e-ink worker subprocess: starting it, streaming its stdout
and stderr, dispatching refreshes and surfacing its errors.
"""
from utils.atomic_io import atomic_write_json
from utils.paths import PROJECT_ROOT

import contextlib
import json
import os
import queue
import statistics
import subprocess
import sys
import threading
import time

# Hardware chatter of the panel drivers, kept out of the log.
_DRIVER_CHATTER = ("Write PON", "Write DRF", "Write POF", "e-Paper busy",
                   "EPD init...", "bcm2835 init success", "Display Done!!")


def _ensure_parent(path):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)


class DisplayWorkerMixin:
    """Showing images on the panel through a worker process, and noticing and
    recovering from a panel that does not respond."""

    _display_fault = None              # {'since', 'attempts', 'message'} in the error state
    _priority_display_pending = False  # the panel is reserved for a priority refresh
    _force_display_clear = False       # the next refresh starts with a blanking pass
    _refresh_times = None              # see _refresh_history()
    _refresh_times_device = None

    def _display_on_epaper_async(self, image_path, block_height=None, block_hash=None,
                                 priority=False):
        """Display image on e-Paper via persistent worker process.

        priority: this frame matters more than whatever else wants the panel.
        Ordinary refreshes give up when one is already running and are content
        to be retried later. The factory reset's delivery image has no later:
        the device powers off straight after, so it waits its turn instead,
        and blocks any ordinary refresh from taking the panel before it.
        """
        if priority:
            self._priority_display_pending = True
        elif self._priority_display_pending:
            print('📌 Display reserved for a priority refresh - skipping this one')
            return

        current_block = self.current_block_height or 0
        if block_height and int(block_height) < int(current_block):
            print(f"⏭️ Skipping e-paper display for old block {block_height} (current: {current_block})")
            self._priority_display_pending = False
            return

        try:
            threading.Thread(target=self._run_display,
                             args=(image_path, block_height, block_hash, priority), daemon=True).start()
        except Exception:
            # A reservation nothing is coming to honour would block every
            # later refresh for the life of the process.
            self._priority_display_pending = False
            raise

    def _run_display(self, image_path, block_height, block_hash, priority):
        """One refresh, and after it the one asked for while the panel was busy."""
        if not self._claim_panel(block_height, priority):
            return
        try:
            self._refresh_panel(image_path, block_height, block_hash)
        finally:
            if priority:
                self._priority_display_pending = False
            self._display_worker_lock.release()
            if self._pending_eink_refresh:
                self._pending_eink_refresh = False
                print("📌 Executing pending e-ink refresh...")
                self._push_eink_image()

    def _claim_panel(self, block_height, priority):
        """Take the panel lock. Returns False if this refresh is not to run now.

        Two full refreshes back to back can leave the panel's BUSY line stuck,
        so an ordinary one does not queue up behind a running one: it is only
        noted that one more is wanted.
        """
        if priority:
            if self._display_worker_lock.acquire(timeout=self.DISPLAY_REFRESH_TIMEOUT_SECS):
                return True
            print('⚠️ Priority refresh gave up waiting for the panel')
            self._priority_display_pending = False
            return False
        if self._display_worker_lock.acquire(blocking=False):
            return True
        self._pending_eink_refresh = True
        print(f"📌 Display busy — queued refresh for block {block_height}")
        return False

    def _refresh_panel(self, image_path, block_height, block_hash):
        """Have the worker show this image and judge how that went."""
        started = time.time()
        print(f"⚙️ Starting e-paper display for block {block_height} at {time.strftime('%H:%M:%S')}")
        try:
            worker = self._get_or_start_display_worker()
        except Exception as e:
            print(f"❌ Could not start display worker: {e}")
            self._emit_display_error(str(e))
            return

        # Timed apart from the worker's start, which costs ~9s of imports on an
        # ARMv6 Pi: the judgement below is about what the panel did.
        panel_started = time.time()
        if (result := self._request_refresh(worker, image_path)) is None:
            return
        duration = time.time() - started
        panel_duration = time.time() - panel_started

        if not result.get("success"):
            error = result.get("error", "unknown error")
            print(f"⚠️ E-paper display failed after {duration:.2f}s: {error}")
            for line in (result.get("traceback") or '').splitlines():
                print(f"   {line}")
            self._emit_display_error(error)
            return

        threshold = self._slow_refresh_threshold()
        if panel_duration > threshold:
            # SPI carries no acknowledgement and e-ink cannot be read back, so
            # a refresh the panel ignored still reports success. The abnormal
            # duration is the only sign of the fault.
            self._recover_display(worker, panel_duration, threshold)
            return
        self._on_panel_refreshed(block_height, block_hash, duration, panel_duration)

    def _request_refresh(self, worker, image_path):
        """Send the image to the worker. Returns its answer, None if there was none."""
        try:
            command = {"image_path": image_path}
            if self._force_display_clear:
                command["full_clear"] = True
                self._force_display_clear = False
            worker.stdin.write(json.dumps(command) + "\n")
            worker.stdin.flush()
        except Exception as e:
            print(f"❌ Failed to send command to display worker: {e}")
            self._kill_display_worker(worker)
            self._emit_display_error(str(e))
            return None

        budget = self.DISPLAY_REFRESH_TIMEOUT_SECS
        try:
            result = self._display_worker_results.get(timeout=budget)
        except queue.Empty:
            device_name = self.config.get("omni_device_name", "unknown")
            print(f"❌ E-paper display timed out after {budget}s")
            print(f"   The selected display driver '{device_name}' may be incorrect.")
            print("   Run: python tools/configure_display.py")
            self._kill_display_worker(worker)
            self._emit_display_error(
                f'Display timed out after {budget}s. The driver "{device_name}" '
                f'may be incorrect. Check Settings → Display.'
            )
            return None
        if result.get("worker_died"):
            print("❌ Display worker died unexpectedly")
            self._kill_display_worker(worker)
            self._emit_display_error("Worker process died")
            return None
        return result

    def _on_panel_refreshed(self, block_height, block_hash, duration, panel_duration):
        """Book a healthy refresh."""
        print(f"✅ E-paper display completed in {duration:.2f}s")
        self._record_refresh_time(panel_duration)
        self._last_display_error = None
        self._consecutive_display_failures = 0
        # The recovery history stops counting against the next genuine fault.
        self._clear_reboot_state()
        if self._display_fault:
            print("✅ e-Paper display recovered — leaving the error state")
            self._set_display_fault(None)

        if block_height and block_hash and int(block_height) >= int(self.last_eink_block_height or 0):
            self.last_eink_block_height = block_height
            self.last_eink_block_hash = block_hash
            if int(block_height) >= int(self.current_block_height or 0):
                print(f"💾 E-ink display tracking updated: Block {block_height}")

        self._emit_display_update(
            status='success',
            message=f'Display updated in {duration:.1f}s',
            block_height=block_height)

    def _emit_display_update(self, **data):
        if self.socketio:
            self.socketio.emit('display_update', {**data, 'timestamp': time.time()})

    def _kill_display_worker(self, proc):
        """Terminate a stuck/failed display worker and clear the reference.

        Dropping the reference alone would leave an orphan that still holds the
        GPIO lines (RST, DC, CS, PWR), which the worker releases on its way
        out. The next worker's driver import would then fail with "GPIO busy"
        and silently fall back to no-hardware mode.
        """
        self._display_worker = None
        if proc is None:
            return
        with contextlib.suppress(Exception):
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    def _get_or_start_display_worker(self):
        """Return the running display worker, starting it if necessary."""
        if self._display_worker and self._display_worker.poll() is None:
            return self._display_worker

        script_path = os.path.join(PROJECT_ROOT, "lib", "display_worker.py")
        # Stale results of a previous worker would pass for answers of this one.
        with contextlib.suppress(queue.Empty):
            while True:
                self._display_worker_results.get_nowait()

        proc = subprocess.Popen(
            [sys.executable, script_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=PROJECT_ROOT
        )
        self._display_worker = proc

        for reader in (self._read_display_worker_stdout, self._read_display_worker_stderr):
            threading.Thread(target=reader, args=(proc,), daemon=True).start()

        # Wait for the worker to finish loading drivers (ready signal)
        try:
            ready = self._display_worker_results.get(timeout=60)
            if ready.get("status") != "ready":
                raise RuntimeError(f"Unexpected worker signal: {ready}")
        except queue.Empty:
            proc.kill()
            raise RuntimeError("Display worker failed to become ready within 60s") from None

        print(f"⚙️ Display worker started (PID {proc.pid})")
        return proc

    def _read_display_worker_stdout(self, proc):
        """Background thread: pipe worker stdout lines into the results queue."""
        try:
            for line in proc.stdout:
                if not (text := line.strip()):
                    continue
                try:
                    self._display_worker_results.put(json.loads(text))
                except json.JSONDecodeError:
                    if all(pattern not in text for pattern in _DRIVER_CHATTER):
                        print(f"   [worker] {text}")
        finally:
            self._display_worker_results.put({"worker_died": True, "success": False})

    def _read_display_worker_stderr(self, proc):
        """Background thread: forward worker stderr to our logs with prefix."""
        with contextlib.suppress(Exception):
            for line in proc.stderr:
                if text := line.strip():
                    print(f"   [worker stderr] {text}")

    # Consecutive display failures (timeout, worker died, etc.) before the display
    # enters the error state. A single failure is often a one-off hiccup (transient
    # hardware busy-line stall, a killed subprocess) rather than a real fault.
    DISPLAY_FAILURE_DISABLE_THRESHOLD = 3

    # The display has three states. Enabled and disabled are the operator's
    # switch, e-ink-display-connected in the config. Error is the app's own
    # finding that the panel is failing, and lives here instead: config saves
    # validate and normalise what they write, and would wipe it.
    # Kept on disk so that the error survives a restart and the SSH banner can
    # show it; a restart in error retries on the first block like any other.
    DISPLAY_FAULT_PATH = os.path.join('cache', 'display_state.json')

    # How long a single push to the panel may take before the app stops waiting
    # for it. The budget has to cover the slowest supported combination: a 13.3"
    # panel on a Pi Zero 1 W needs around 71s of panel time for a plain refresh
    # and another ~31s when a blanking pass comes first, on one ARMv6 core that
    # is also running the web app, Tor and the relay sockets. Too small a budget turns a
    # healthy slow panel into a permanent error state, because every retry then
    # fails for want of time rather than for any fault.
    DISPLAY_REFRESH_TIMEOUT_SECS = 240

    # What counts as an abnormal refresh, until this device has told us. SPI
    # carries no acknowledgement, so a refresh the panel ignored still reports
    # success - an abnormal duration is the only signal there is. Sized for the
    # slowest supported combination (a 13.3" panel on a Pi Zero 1 W: ~71s plain,
    # ~102s with a blanking pass), because a threshold below what a healthy push
    # costs marks a working panel faulty, and the recovery that follows makes
    # the next push slower still. Replaced by the measured threshold below once
    # enough healthy refreshes have been seen.
    DISPLAY_SLOW_REFRESH_SECS = 150

    # Rather than one constant for panels whose healthy refresh differs by an
    # order of magnitude - ~71s for a 13.3" on a Pi Zero 1 W, a few seconds for
    # a small panel on a Pi 4 - the threshold is measured from this device's own
    # healthy refreshes. A number tuned for the slowest device is so loose on
    # the fastest that a panel ignoring its refreshes is never noticed, which is
    # the whole point of the check.
    #
    # Only refreshes judged healthy are recorded. Feeding an abnormal one back
    # in would raise the median that judged it, and the detector would learn to
    # accept the fault it is there to catch.
    DISPLAY_REFRESH_FACTOR = 2.5
    DISPLAY_REFRESH_HISTORY_LEN = 10
    DISPLAY_REFRESH_HISTORY_MIN = 5

    # Below this the threshold is jitter, not evidence: a panel that normally
    # finishes in a few seconds would otherwise be called faulty by any ordinary
    # scheduling hiccup on a single core.
    DISPLAY_REFRESH_FLOOR_SECS = 30

    # Kept on disk so a restart does not go back to the fallback above and spend
    # another DISPLAY_REFRESH_HISTORY_MIN blocks - roughly an hour - before the
    # threshold fits the hardware again.
    DISPLAY_REFRESH_HISTORY_PATH = os.path.join('cache', 'display_refresh_times.json')

    # And beyond this, nothing legitimate is happening. The run that wedged a
    # panel in the field took 857s. Separate from the threshold above because
    # this one is allowed to reboot the device, and a merely slow refresh must
    # never do that.
    DISPLAY_WEDGE_REFRESH_SECS = 300

    # A reboot that does not fix it must not become a loop.
    DISPLAY_REBOOT_MIN_INTERVAL = 6 * 3600

    # And after this many recovery reboots without a healthy refresh in between,
    # rebooting is not the answer and repeating it only takes the dashboard down
    # too. The count clears the moment a refresh comes back inside its normal
    # duration, so a device that recovers starts again from zero.
    DISPLAY_REBOOT_MAX_ATTEMPTS = 2

    # Held on disk, not in memory: this is the one piece of state that has to
    # outlive the very reboot it governs. Otherwise a panel a reboot cannot fix
    # would be rebooted on every boot, without even tripping the power-cycle
    # threshold, since these reboots write the marker that excludes them from it.
    DISPLAY_REBOOT_STATE_PATH = os.path.join('cache', '.eink-recovery-reboot')

    # ── Refresh-time history: what is normal on this device ────────

    def _refresh_history(self):
        """This device's recent healthy panel durations, newest last."""
        device = self.config.get('omni_device_name')
        hist = self._refresh_times
        # The panel can be changed while the app runs, so the window held in
        # memory is only this panel's.
        if hist is not None and self._refresh_times_device == device:
            return hist
        hist = []
        try:
            with open(self.DISPLAY_REFRESH_HISTORY_PATH, encoding='utf-8') as fh:
                data = json.load(fh)
            # Durations measured on one panel say nothing about another, and the
            # panel is the operator's to change in Settings. A history from the
            # device that was there before would judge the new one on the old
            # one's pace - far too loose after a 13.3" is swapped for a 7.3".
            if isinstance(data, dict) and data.get('device') == device:
                hist = [float(v) for v in data.get('times') or []
                        if isinstance(v, (int, float)) and v > 0]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as e:
            print(f"⚠️ Ignoring an unreadable refresh history: {e}")
        hist = hist[-self.DISPLAY_REFRESH_HISTORY_LEN:]
        self._refresh_times = hist
        self._refresh_times_device = device
        return hist

    def _record_refresh_time(self, seconds):
        """Remember a healthy panel duration, keeping the window bounded."""
        hist = self._refresh_history()
        hist.append(float(seconds))
        del hist[:-self.DISPLAY_REFRESH_HISTORY_LEN]
        try:
            _ensure_parent(self.DISPLAY_REFRESH_HISTORY_PATH)
            atomic_write_json(self.DISPLAY_REFRESH_HISTORY_PATH,
                              {'device': self.config.get('omni_device_name'),
                               'times': [round(v, 2) for v in hist]})
        except OSError as e:
            # The window in memory still serves this run; only a restart loses it.
            print(f"⚠️ Could not record the refresh time: {e}")

    def _slow_refresh_threshold(self):
        """The duration beyond which a refresh on this device has not behaved.

        A multiple of the median of recent healthy refreshes, so the check fits
        whatever panel and Pi this device happens to be. The median, not the
        mean: one refresh that ran long before the ladder caught it would drag a
        mean up and loosen the very check that flagged it.

        Never above the budget a refresh is given - a threshold the duration
        cannot reach would retire the check silently, leaving the timeout as the
        only detector and abnormal-but-finishing refreshes invisible.
        """
        hist = self._refresh_history()
        if len(hist) < self.DISPLAY_REFRESH_HISTORY_MIN:
            return self.DISPLAY_SLOW_REFRESH_SECS
        return max(self.DISPLAY_REFRESH_FLOOR_SECS,
                   min(statistics.median(hist) * self.DISPLAY_REFRESH_FACTOR,
                       self.DISPLAY_REFRESH_TIMEOUT_SECS))

    def _read_reboot_state(self):
        """(timestamp, count) of recovery reboots so far, or (None, 0)."""
        try:
            with open(self.DISPLAY_REBOOT_STATE_PATH, encoding='utf-8') as fh:
                d = json.load(fh)
            return d.get('at'), int(d.get('count', 0))
        except (OSError, ValueError):
            return None, 0

    def _clear_reboot_state(self):
        """Forget the recovery history — called when a refresh behaves again."""
        with contextlib.suppress(OSError):
            os.remove(self.DISPLAY_REBOOT_STATE_PATH)

    def _recover_display(self, worker, display_duration, threshold):
        """Escalate after a refresh that ran far outside its normal duration.

        Three rungs, cheapest first, mirroring utils/tor_recovery:

          1. Kill the worker, so the next push runs in a fresh process against a
             freshly initialised driver.
          2. Ask that push for a blanking pass, in case the controller needs
             re-initialising rather than just redrawing.
          3. Reboot. Blunt, opt-in and rate-limited - and the only step observed
             to bring a wedged panel back, because neither a new process nor a
             standalone Init/Clear reaches the kernel-level GPIO and SPI state
             that a restart leaves untouched.
        """
        device_name = self.config.get("omni_device_name", "unknown")
        print(f"⚠️ E-paper refresh took {display_duration:.0f}s — beyond the "
              f"{threshold:.0f}s this device needs for '{device_name}'. "
              f"Treating it as a failure.")

        self._kill_display_worker(worker)
        self._force_display_clear = True
        print("🔧 Display worker killed; the next refresh gets a full clear pass")

        self._emit_display_update(
            status='warning',
            message=f'The e-ink refresh took {display_duration:.0f}s and may not have '
                    f'reached the panel. Recovering.')

        if display_duration < self.DISPLAY_WEDGE_REFRESH_SECS:
            return

        if not self.config.get('eink_auto_reboot', True):
            print("ℹ️ The panel looks wedged. Set eink_auto_reboot to let mempaper "
                  "reboot the device, which is the only step known to clear this.")
            return

        self._reboot_for_display()

    def _reboot_for_display(self):
        """Reboot to recover a wedged panel, as often as the limits allow."""
        last, attempts = self._read_reboot_state()
        if attempts >= self.DISPLAY_REBOOT_MAX_ATTEMPTS:
            print(f"⚠️ The panel is still not responding after "
                  f"{attempts} recovery reboot(s). Rebooting again will not fix "
                  f"it — the display needs looking at. Leaving the device up.")
            return
        if last and time.time() - last < self.DISPLAY_REBOOT_MIN_INTERVAL:
            print("ℹ️ The panel looks wedged again, but a recovery reboot was "
                  "already tried recently — leaving it alone.")
            return

        try:
            _ensure_parent(self.DISPLAY_REBOOT_STATE_PATH)
            with open(self.DISPLAY_REBOOT_STATE_PATH, 'w', encoding='utf-8') as fh:
                json.dump({'at': time.time(), 'count': attempts + 1}, fh)
        except OSError as e:
            # Unable to record the attempt means unable to bound the next one.
            print(f"⚠️ Could not record the recovery reboot ({e}) — not rebooting, "
                  f"because without that record this would repeat every boot.")
            return
        print("⚙️ Rebooting to recover the display — a restart does not clear this.")
        try:
            # So that the next boot does not count toward the power-cycle reset.
            _ensure_parent(self.GRACEFUL_REBOOT_MARKER_PATH)
            with open(self.GRACEFUL_REBOOT_MARKER_PATH, 'w', encoding='utf-8'):
                pass
        except OSError as e:
            print(f"⚠️ Could not write the graceful-reboot marker: {e}")
        try:
            subprocess.run(['sudo', '-n', 'systemctl', 'reboot'],
                           timeout=30, capture_output=True)
        except Exception as e:
            print(f"⚠️ Could not reboot: {e}")

    # ── Display state: enabled / disabled / error ──────────────────

    def _display_state(self):
        """'disabled' (operator's switch off), 'error' or 'enabled'."""
        if not self.config.get('e-ink-display-connected', True):
            return 'disabled'
        return 'error' if self._display_fault else 'enabled'

    def _set_display_fault(self, fault):
        """Enter (a dict) or leave (None) the error state, and persist it.

        self.e_ink_enabled follows: it means "push to the panel now", which is
        the operator's switch with the error state taken out.
        """
        self._display_fault = fault
        self.e_ink_enabled = bool(self.config.get('e-ink-display-connected', True)
                                  and fault is None)
        try:
            if fault is None:
                if os.path.exists(self.DISPLAY_FAULT_PATH):
                    os.remove(self.DISPLAY_FAULT_PATH)
            else:
                _ensure_parent(self.DISPLAY_FAULT_PATH)
                atomic_write_json(self.DISPLAY_FAULT_PATH, {'state': 'error', **fault})
        except OSError as e:
            # Only the restart and the SSH banner lose out; the state in memory
            # is what the running app goes by.
            print(f"⚠️ Could not record the display state: {e}")

    def _load_display_state(self):
        """Startup: pick up an error state the previous run left behind.

        A display the operator has switched off is off, whatever the last run
        found, so its stale error is dropped rather than retried.
        """
        fault = None
        try:
            with open(self.DISPLAY_FAULT_PATH, encoding='utf-8') as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get('state') == 'error':
                fault = {'since': float(data.get('since') or time.time()),
                         'attempts': int(data.get('attempts') or 0),
                         'message': str(data.get('message') or '')}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError) as e:
            print(f"⚠️ Ignoring an unreadable display state file: {e}")
        if fault and not self.config.get('e-ink-display-connected', True):
            fault = None
        self._set_display_fault(fault)
        if fault:
            print("⚠️ e-Paper display is in the error state from the last run — "
                  "retrying it on the first block.")

    def _retry_display_in_error(self):
        """Give a display in the error state one refresh. Called per new block.

        Returns True when the caller should push this block to the panel. One
        try per block - roughly every ten minutes - is gentle on hardware that
        is already misbehaving, and still brings it back without a restart or
        anyone opening the dashboard once the fault clears: a power dip, a
        panel slow to come up after an outage, a cable reseated.

        Never applies to a display the operator switched off.
        """
        if not (fault := self._display_fault) or not self.config.get('e-ink-display-connected', True):
            return False
        if not self._display_worker_lock.acquire(blocking=False):
            return False  # a refresh is still running; the next block tries
        try:
            # Start from a fresh driver: the worker left over from the failures
            # may still hold the panel in whatever state made it fail.
            self._kill_display_worker(self._display_worker)
        finally:
            self._display_worker_lock.release()
        fault['attempts'] = fault.get('attempts', 0) + 1
        self._set_display_fault(fault)  # persist the count; stays in error
        # A blanking pass only on the way in. It costs roughly as much again as
        # the refresh it precedes, so asking for one on every retry can put the
        # pair beyond the budget on a slow panel - and then no retry can ever
        # succeed, whatever the panel is doing. A pass that did not help the
        # first time will not help the twentieth either.
        if fault['attempts'] == 1:
            self._force_display_clear = True
        # One failure is enough to settle it until the next block.
        self._consecutive_display_failures = self.DISPLAY_FAILURE_DISABLE_THRESHOLD - 1
        print(f"🔁 e-Paper display is in the error state — retry {fault['attempts']} "
              f"on this block.")
        return True

    def _emit_display_error(self, message):
        self._last_display_error = {'message': message, 'timestamp': time.time()}
        self._consecutive_display_failures += 1

        if self._consecutive_display_failures < self.DISPLAY_FAILURE_DISABLE_THRESHOLD:
            print(f"⚠️ Display error ({self._consecutive_display_failures}/{self.DISPLAY_FAILURE_DISABLE_THRESHOLD} "
                  f"before the error state): {message}")
        elif self.config.get('e-ink-display-connected', True):
            # Error state: stop pushing every refresh at a panel that keeps
            # failing (wrong driver, SPI error, a wedged controller). The
            # operator's switch is left as it is; one retry per block follows.
            if (fault := self._display_fault) is None:
                fault = {'since': time.time(), 'attempts': 0}
                print(f"⚠️ e-Paper display entered the error state after "
                      f"{self._consecutive_display_failures} consecutive failures — "
                      f"retrying once per new block.")
            fault['message'] = message
            self._set_display_fault(fault)
        self._emit_display_update(
            status='error',
            message=message,
            display_state=self._display_state(),
            display_disabled=not self.e_ink_enabled)
