"""The persistent e-ink worker subprocess: starting it, streaming its stdout
and stderr, dispatching refreshes and surfacing its errors.
"""
from utils.paths import PROJECT_ROOT

import subprocess
import json
import os
import queue
import threading
import time


class DisplayWorkerMixin:
    """The persistent e-ink worker subprocess: starting it, streaming its stdout"""

    def _display_on_epaper_async(self, image_path, block_height=None, block_hash=None,
                                 priority=False):
        """Display image on e-Paper via persistent worker process.

        priority: this frame matters more than whatever else wants the panel.
        Ordinary refreshes give up when one is already running - two full
        refreshes back to back can wedge the BUSY line - and are content to
        be retried later. The factory reset's delivery image has no later:
        the device powers off straight after, so it waits its turn instead,
        and blocks any ordinary refresh from taking the panel before it.
        """

        if priority:
            self._priority_display_pending = True
        elif getattr(self, '_priority_display_pending', False):
            # A frame that must reach the panel is on its way; anything
            # ordinary would only be overwritten by it moments later.
            print('📌 Display reserved for a priority refresh - skipping this one')
            return

        # Skip immediately if this block is already superseded
        if block_height:
            current_block = getattr(self, 'current_block_height', 0) or 0
            if int(block_height) < int(current_block):
                print(f"⏭️ Skipping e-paper display for old block {block_height} (current: {current_block})")
                # Nothing will reach the finally below to lift the reservation.
                self._priority_display_pending = False
                return

        def display_in_worker():
            # Non-blocking: if a display is already running, don't queue a second
            # worker call right behind it. Two full hardware refreshes back-to-back
            # (e.g. a settings change firing moments after a block-triggered refresh)
            # can leave the panel's BUSY line stuck, hanging the driver until the
            # refresh budget runs out. Just remember to refresh once more when free.
            if priority:
                # Waits, where an ordinary refresh would have given up, for as
                # long as the worker itself is given.
                if not self._display_worker_lock.acquire(
                        timeout=self.DISPLAY_REFRESH_TIMEOUT_SECS):
                    print('⚠️ Priority refresh gave up waiting for the panel')
                    self._priority_display_pending = False
                    return
            elif not self._display_worker_lock.acquire(blocking=False):
                self._pending_eink_refresh = True
                print(f"📌 Display busy — queued refresh for block {block_height}")
                return

            try:
                display_start = time.time()
                print(f"⚙️ Starting e-paper display for block {block_height} at {time.strftime('%H:%M:%S')}")

                try:
                    worker = self._get_or_start_display_worker()
                except Exception as e:
                    print(f"❌ Could not start display worker: {e}")
                    self._emit_display_error(str(e))
                    return

                # Starting a worker costs ~9s of interpreter and driver import
                # on an ARMv6 Pi, and that is not panel time. Timed separately
                # so the judgement below is made on what the panel actually did:
                # a refresh that follows a worker restart would otherwise be
                # inflated by exactly that startup, which is the case the
                # recovery ladder judges most harshly.
                panel_start = time.time()
                try:
                    _cmd = {"image_path": image_path}
                    # Set by the recovery ladder after an abnormal refresh, and
                    # consumed once: the blanking pass is expensive and is a
                    # recovery step, not a mode.
                    if getattr(self, '_force_display_clear', False):
                        _cmd["full_clear"] = True
                        self._force_display_clear = False
                    worker.stdin.write(json.dumps(_cmd) + "\n")
                    worker.stdin.flush()
                except Exception as e:
                    print(f"❌ Failed to send command to display worker: {e}")
                    self._kill_display_worker(worker)  # force restart next time
                    self._emit_display_error(str(e))
                    return

                budget = self.DISPLAY_REFRESH_TIMEOUT_SECS
                try:
                    result = self._display_worker_results.get(timeout=budget)
                except queue.Empty:
                    device_name = self.config.get("omni_device_name", "unknown")
                    print(f"❌ E-paper display timed out after {budget}s")
                    print(f"   The selected display driver '{device_name}' may be incorrect.")
                    print(f"   Run: python tools/configure_display.py")
                    # Kill the stuck worker rather than abandoning it — an orphaned
                    # process still holds the GPIO lines (e.g. RST), so the next
                    # worker's driver import fails with "GPIO busy"/"pin already in
                    # use" and silently falls back to no-hardware mode from then on.
                    self._kill_display_worker(worker)
                    self._emit_display_error(
                        f'Display timed out after {budget}s. The driver "{device_name}" '
                        f'may be incorrect. Check Settings → Display.'
                    )
                    return

                display_duration = time.time() - display_start
                panel_duration = time.time() - panel_start

                if result.get("worker_died"):
                    print(f"❌ Display worker died unexpectedly")
                    self._kill_display_worker(worker)
                    self._emit_display_error("Worker process died")
                    return

                slow_threshold = self._slow_refresh_threshold()
                if result.get("success") and panel_duration > slow_threshold:
                    # The driver returned success, but took far longer than this
                    # panel ever needs. SPI carries no acknowledgement and e-ink
                    # cannot be read back, so a refresh the panel ignored still
                    # reports success in a normal-looking time - which means the
                    # abnormal one is the only moment the fault is visible at
                    # all. Spend it.
                    self._recover_display(worker, panel_duration, slow_threshold)
                elif result.get("success"):
                    print(f"✅ E-paper display completed in {display_duration:.2f}s")
                    # Only healthy refreshes calibrate the threshold.
                    self._record_refresh_time(panel_duration)
                    self._last_display_error = None  # clear any previous error
                    self._consecutive_display_failures = 0
                    # The panel is behaving, so the recovery history stops
                    # counting against the next genuine fault.
                    self._clear_reboot_state()
                    if getattr(self, '_display_fault', None):
                        print("✅ e-Paper display recovered — leaving the error state")
                        self._set_display_fault(None)

                    # Update block tracking if this result is still current
                    if block_height and block_hash:
                        current_height = getattr(self, 'last_eink_block_height', 0) or 0
                        latest_block = getattr(self, 'current_block_height', 0) or 0
                        if int(block_height) >= int(current_height):
                            self.last_eink_block_height = block_height
                            self.last_eink_block_hash = block_hash
                            # Only log if this is actually the latest block (avoid confusion)
                            if int(block_height) >= int(latest_block):
                                print(f"💾 E-ink display tracking updated: Block {block_height}")

                    if hasattr(self, 'socketio'):
                        self.socketio.emit('display_update', {
                            'status': 'success',
                            'message': f'Display updated in {display_duration:.1f}s',
                            'block_height': block_height,
                            'timestamp': time.time()
                        })
                else:
                    error = result.get("error", "unknown error")
                    print(f"⚠️ E-paper display failed after {display_duration:.2f}s: {error}")
                    if result.get("traceback"):
                        for line in result["traceback"].splitlines():
                            print(f"   {line}")
                    self._emit_display_error(error)
            finally:
                if priority:
                    self._priority_display_pending = False
                self._display_worker_lock.release()
                # Run any refresh that came in while we were busy, now that we're free.
                if getattr(self, '_pending_eink_refresh', False):
                    self._pending_eink_refresh = False
                    print(f"📌 Executing pending e-ink refresh...")
                    threading.Thread(
                        target=self._display_on_epaper_async,
                        args=(self._eink_worker_path(), self.current_block_height, self.current_block_hash),
                        daemon=True
                    ).start()

        try:
            threading.Thread(target=display_in_worker, daemon=True).start()
        except Exception:
            # A reservation nothing is coming to honour would block every
            # later refresh for the life of the process.
            self._priority_display_pending = False
            raise

    def _kill_display_worker(self, proc):
        """Terminate a stuck/failed display worker and clear the reference.

        Must be used instead of just setting self._display_worker = None: the
        worker's atexit/SIGTERM handler releases its GPIO claims (RST, DC, CS,
        PWR) on the way out. Abandoning the Popen object without killing the
        process leaves it running as an orphan that still holds those pins, so
        the next worker's driver import fails with "GPIO busy" and the display
        silently falls back to no-hardware mode for the rest of the process's life.
        """
        self._display_worker = None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        except Exception:
            pass

    def _get_or_start_display_worker(self):
        """Return the running display worker, starting it if necessary."""
        import subprocess
        import sys

        if self._display_worker and self._display_worker.poll() is None:
            return self._display_worker

        # Start fresh worker
        script_path = os.path.join(PROJECT_ROOT, "lib", "display_worker.py")
        # Drain any stale results from a previous worker
        while not self._display_worker_results.empty():
            try:
                self._display_worker_results.get_nowait()
            except queue.Empty:
                break

        proc = subprocess.Popen(
            [sys.executable, script_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=PROJECT_ROOT
        )
        self._display_worker = proc

        # Start background thread that reads worker stdout into the results queue
        threading.Thread(
            target=self._read_display_worker_stdout,
            args=(proc,),
            daemon=True
        ).start()
        
        # Start background thread to forward worker stderr to our logs
        threading.Thread(
            target=self._read_display_worker_stderr,
            args=(proc,),
            daemon=True
        ).start()

        # Wait for the worker to finish loading drivers (ready signal)
        try:
            ready = self._display_worker_results.get(timeout=60)
            if ready.get("status") != "ready":
                raise RuntimeError(f"Unexpected worker signal: {ready}")
        except queue.Empty:
            proc.kill()
            raise RuntimeError("Display worker failed to become ready within 60s")

        print(f"⚙️ Display worker started (PID {proc.pid})")
        return proc

    def _read_display_worker_stdout(self, proc):
        """Background thread: pipe worker stdout lines into the results queue."""
        # Patterns to suppress (verbose hardware status messages)
        suppress_patterns = [
            "Write PON", "Write DRF", "Write POF",
            "e-Paper busy", "e-Paper busy H", "e-Paper busy H release",
            "EPD init...", "bcm2835 init success", "Display Done!!"
        ]
        
        try:
            for line in proc.stdout:
                line = line.strip()
                if line:
                    try:
                        self._display_worker_results.put(json.loads(line))
                    except json.JSONDecodeError:
                        # Filter out verbose hardware status messages
                        if not any(pattern in line for pattern in suppress_patterns):
                            # Log non-JSON output from worker (debugging info)
                            print(f"   [worker] {line}")
        finally:
            # Check if there's stderr output to provide better error context
            stderr_output = ""
            try:
                # Try to read any remaining stderr (non-blocking)
                if proc.stderr:
                    remaining = proc.stderr.read()
                    if remaining:
                        stderr_output = remaining.strip()
            except Exception:
                pass
            
            # Notify any waiting caller that the worker died
            error_msg = "Worker process died"
            if stderr_output:
                error_msg = f"Worker process died: {stderr_output[:200]}"  # Limit length
            self._display_worker_results.put({
                "worker_died": True, 
                "success": False,
                "error": error_msg
            })

    def _read_display_worker_stderr(self, proc):
        """Background thread: forward worker stderr to our logs with prefix."""
        try:
            for line in proc.stderr:
                line = line.strip()
                if line:
                    # Forward stderr from worker to our logs
                    print(f"   [worker stderr] {line}")
        except Exception:
            pass

    # Consecutive display failures (timeout, worker died, etc.) before the display
    # enters the error state. A single failure is often a one-off hiccup (transient
    # hardware busy-line stall, a killed subprocess) rather than a real fault.
    DISPLAY_FAILURE_DISABLE_THRESHOLD = 3

    # The display has three states. Enabled and disabled are the operator's
    # switch, e-ink-display-connected in the config. Error is the app's own
    # finding that the panel is failing, and lives here instead: config saves
    # validate and normalise what they write, and the auto-disable marker that
    # used to share the config was wiped by its own save, leaving a broken panel
    # indistinguishable from a switched-off one - dark until someone noticed.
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
    # outlive the very reboot it governs. Keeping it in an attribute meant every
    # boot started with a clean slate, so a panel a reboot could not fix would
    # be rebooted again on the next boot, and the next - forever, and without
    # even tripping the power-cycle panic threshold, because these reboots
    # deliberately write the graceful marker that excludes them from it.
    DISPLAY_REBOOT_STATE_PATH = os.path.join('cache', '.eink-recovery-reboot')

    # ── Refresh-time history: what is normal on this device ────────

    def _refresh_history(self):
        """This device's recent healthy panel durations, newest last."""
        device = self.config.get('omni_device_name')
        hist = getattr(self, '_refresh_times', None)
        # The panel can be changed while the app runs, so the window held in
        # memory is only this panel's.
        if hist is not None and getattr(self, '_refresh_times_device', None) == device:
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
            from utils.atomic_io import atomic_write_json
            os.makedirs(os.path.dirname(self.DISPLAY_REFRESH_HISTORY_PATH) or '.',
                        exist_ok=True)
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
        ordered = sorted(hist)
        mid = len(ordered) // 2
        median = (ordered[mid] if len(ordered) % 2
                  else (ordered[mid - 1] + ordered[mid]) / 2)
        return max(self.DISPLAY_REFRESH_FLOOR_SECS,
                   min(median * self.DISPLAY_REFRESH_FACTOR,
                       self.DISPLAY_REFRESH_TIMEOUT_SECS))

    def _read_reboot_state(self):
        """(timestamp, count) of recovery reboots so far, or (None, 0)."""
        import json as _json
        try:
            with open(self.DISPLAY_REBOOT_STATE_PATH, encoding='utf-8') as fh:
                d = _json.load(fh)
            return d.get('at'), int(d.get('count', 0))
        except (OSError, ValueError, _json.JSONDecodeError):
            return None, 0

    def _clear_reboot_state(self):
        """Forget the recovery history — called when a refresh behaves again."""
        try:
            os.remove(self.DISPLAY_REBOOT_STATE_PATH)
        except OSError:
            pass

    def _recover_display(self, worker, display_duration, threshold=None):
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
        threshold = threshold if threshold is not None else self._slow_refresh_threshold()
        print(f"⚠️ E-paper refresh took {display_duration:.0f}s — beyond the "
              f"{threshold:.0f}s this device needs for '{device_name}'. "
              f"Treating it as a failure.")

        self._kill_display_worker(worker)
        self._force_display_clear = True
        print("🔧 Display worker killed; the next refresh gets a full clear pass")

        if hasattr(self, 'socketio') and self.socketio:
            self.socketio.emit('display_update', {
                'status': 'warning',
                'message': f'The e-ink refresh took {display_duration:.0f}s and may not have '
                           f'reached the panel. Recovering.',
                'timestamp': time.time()
            })

        if display_duration < self.DISPLAY_WEDGE_REFRESH_SECS:
            return

        if not self.config.get('eink_auto_reboot', True):
            print("ℹ️ The panel looks wedged. Set eink_auto_reboot to let mempaper "
                  "reboot the device, which is the only step known to clear this.")
            return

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

        import json as _json
        try:
            os.makedirs(os.path.dirname(self.DISPLAY_REBOOT_STATE_PATH) or '.',
                        exist_ok=True)
            with open(self.DISPLAY_REBOOT_STATE_PATH, 'w', encoding='utf-8') as fh:
                _json.dump({'at': time.time(), 'count': attempts + 1}, fh)
        except OSError as e:
            # Unable to record the attempt means unable to bound the next one.
            print(f"⚠️ Could not record the recovery reboot ({e}) — not rebooting, "
                  f"because without that record this would repeat every boot.")
            return
        print("⚙️ Rebooting to recover the display — a restart does not clear this.")
        try:
            # The same marker the web UI writes, so the next boot counts this as
            # an intentional reboot rather than toward the panic-reset threshold.
            marker = getattr(self, 'GRACEFUL_REBOOT_MARKER_PATH', None)
            if marker:
                os.makedirs(os.path.dirname(marker) or '.', exist_ok=True)
                with open(marker, 'w', encoding='utf-8') as fh:
                    fh.write('')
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
        return 'error' if getattr(self, '_display_fault', None) else 'enabled'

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
                from utils.atomic_io import atomic_write_json
                os.makedirs(os.path.dirname(self.DISPLAY_FAULT_PATH) or '.', exist_ok=True)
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
            with open(self.DISPLAY_FAULT_PATH, 'r', encoding='utf-8') as fh:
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
        fault = getattr(self, '_display_fault', None)
        if not fault or not self.config.get('e-ink-display-connected', True):
            return False
        if not self._display_worker_lock.acquire(blocking=False):
            return False  # a refresh is still running; the next block tries
        try:
            # Start from a fresh driver: the worker left over from the failures
            # may still hold the panel in whatever state made it fail.
            self._kill_display_worker(getattr(self, '_display_worker', None))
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
        self._consecutive_display_failures = getattr(self, '_consecutive_display_failures', 0) + 1

        if self._consecutive_display_failures < self.DISPLAY_FAILURE_DISABLE_THRESHOLD:
            print(f"⚠️ Display error ({self._consecutive_display_failures}/{self.DISPLAY_FAILURE_DISABLE_THRESHOLD} "
                  f"before the error state): {message}")
        elif self.config.get('e-ink-display-connected', True):
            # Error state: stop pushing every refresh at a panel that keeps
            # failing (wrong driver, SPI error, a wedged controller). The
            # operator's switch is left as it is; one retry per block follows.
            fault = getattr(self, '_display_fault', None)
            if fault is None:
                fault = {'since': time.time(), 'attempts': 0}
                print(f"⚠️ e-Paper display entered the error state after "
                      f"{self._consecutive_display_failures} consecutive failures — "
                      f"retrying once per new block.")
            fault['message'] = message
            self._set_display_fault(fault)
        if hasattr(self, 'socketio'):
            self.socketio.emit('display_update', {
                'status': 'error',
                'message': message,
                'display_state': self._display_state(),
                'display_disabled': not self.e_ink_enabled,
                'timestamp': time.time()
            })
