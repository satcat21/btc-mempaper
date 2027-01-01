"""Rebuilding, in this process, packages whose wheels do not suit this CPU.

Used where the device has no mempaper-build.service to hand the work to.
"""

import os
import time

from utils.service_control import restart_now
from utils.wheel_platform import (SOURCE_BUILD_TIMEOUT, WHEEL_FETCH_TIMEOUT,
                                  format_flag, incompatible_dists, platform_tag,
                                  queue_order, rebuild)

# Lines and events kept for a page that loads later. Bounded: they are held for
# hours in a process with 512 MB to work with.
KEPT_LINES = 200

# pip and the compilers under it emit thousands of lines per build. One every
# few seconds is enough to show that the build is moving.
OUTPUT_INTERVAL_SECONDS = 5


class WheelRebuild:
    """One run over the packages that need rebuilding.

    `state` is what the config page reads; `send(event, data)` tells the
    browsers that are connected now.
    """

    def __init__(self, wanted, flag_path, pip, send):
        self.flag_path = flag_path
        self.pip = pip
        self.send = send
        self.target = platform_tag()
        self.queue = queue_order(wanted)
        self.last_output_at = 0.0
        self.stopping = False
        self._end_build = None
        self.state = {
            'running': True, 'target': self.target, 'total': len(self.queue), 'index': 0,
            'current': None, 'rebuilt': [], 'failed': [], 'log': [], 'events': [],
        }

    def run(self):
        """Rebuild every package, then restart to load the rebuilt ones."""
        ordered = list(self.queue)
        rebuilt, failed = [], []
        self._log(f"Rebuilding {len(ordered)} package(s) for {self.target}. This can take "
                  f"hours; leave the device powered on. After an interruption "
                  f"it has to be started again, and the package building at the "
                  f"time has to be redone.")
        self._emit('wheel_rebuild_started', {
            'total': len(ordered), 'target': self.target,
            'packages': [name for name, _, _ in ordered]})

        for index, (name, version, _) in enumerate(ordered, start=1):
            ok = self._rebuild_package(index, name, version)
            if self.stopping and not ok:
                self._finish_stopped(rebuilt, failed)
                return
            (rebuilt if ok else failed).append(name)

        self._log(f"Wheel rebuild finished for {self.target}: "
                  f"{len(rebuilt)} rebuilt, {len(failed)} failed")
        self.state.update({'running': False, 'current': None,
                           'rebuilt': rebuilt, 'failed': failed})
        self._emit('wheel_rebuild_done', {
            'rebuilt': rebuilt, 'failed': failed, 'target': self.target,
            'restarting': bool(rebuilt)})

        # The running process already imported the old binaries, so the rebuilt
        # ones are only in use after a restart.
        if rebuilt:
            time.sleep(3)
            try:
                restart_now()
            except Exception as e:
                self._log(f"Service restart failed: {e}")

    def stop(self):
        """End the build in progress. What is left stays in the queue."""
        self.stopping = True
        if self._end_build:
            self._end_build()

    def _build_started(self, end_build):
        self._end_build = end_build
        if self.stopping:
            end_build()

    def _finish_stopped(self, rebuilt, failed):
        self._log("Stopped on request; what is left is kept for next time")
        self._emit('stopped', {})
        self.state.update({'running': False, 'current': None,
                           'rebuilt': rebuilt, 'failed': failed})

    def _rebuild_package(self, index, name, version):
        """Rebuild one package unless that happened already. True if it now suits."""
        if self.stopping:
            return False
        progress = {'name': name, 'index': index, 'total': self.state['total']}
        # Rebuilding one package rebuilds its dependencies too, so a package
        # queued earlier may already be correct by the time its turn comes.
        # Skipping it saves tens of minutes per hit.
        if not _is_incompatible(name):
            self._log(f"{name}=={version} already built for {self.target} - skipping")
            self._dequeue(name)
            self._emit('wheel_rebuild_progress', {**progress, 'ok': True, 'skipped': True})
            return True

        self.state.update({'index': index, 'current': name})
        self._log(f"Reinstalling {name}=={version} for {self.target}...")
        self._emit('wheel_rebuild_progress', {**progress, 'building': True})

        # The attempt is recorded before it is made. A build heavy enough to take
        # the whole process down never reaches the failure path, so counting
        # afterwards would leave the package first in the queue and retry it on
        # every restart, with everything behind it never reached.
        self.queue = [(n, v, tries + (n == name)) for n, v, tries in self.queue]
        self._save_queue()

        ok = self._install(name, version, progress)
        if self.stopping and not ok:
            # Stopping it says nothing about whether it can be built.
            self.queue = [(n, v, tries - (n == name)) for n, v, tries in self.queue]
            self._save_queue()
            return False
        # Saved after every package, so a restart mid-run keeps the hours spent.
        # A failed one goes to the back of the queue: a restart should spend its
        # time on the packages that can build here.
        self._dequeue(name, requeue=not ok)
        self._emit('wheel_rebuild_progress', {**progress, 'ok': ok})
        return ok

    def _install(self, name, version, progress):
        """Install a build for this CPU: a published wheel if there is one, else from source.

        Fetching a wheel takes seconds where building the same package takes an
        hour, and the index the device already uses carries armv6l builds for
        most of them. pip reports success for a wheel that is still built for
        somewhere else, so the result is checked rather than trusted.
        """
        self.last_output_at = 0.0

        def on_line(line):
            now = time.monotonic()
            if now - self.last_output_at >= OUTPUT_INTERVAL_SECONDS:
                self.last_output_at = now
                self._log(line)
                self._emit('wheel_rebuild_output', {**progress, 'line': line})

        ok, _ = rebuild(self.pip, name, version, source=False,
                        timeout=WHEEL_FETCH_TIMEOUT, on_line=on_line,
                        on_start=self._build_started)
        if ok and not _is_incompatible(name):
            self._log(f"{name}=={version} now built for {self.target} (published wheel)")
            return True
        if self.stopping:
            return False
        if ok:
            self._log(f"The published wheel for {name} still holds code this CPU cannot run")

        self._log(f"Building {name}=={version} from source for {self.target} "
                  f"(this can take hours)...")
        ok, output = rebuild(self.pip, name, version, source=True,
                             timeout=SOURCE_BUILD_TIMEOUT, on_line=on_line,
                             on_start=self._build_started)
        if ok:
            self._log(f"{name}=={version} now built for {self.target} (built here)")
        elif not self.stopping:
            self._log(f"Could not rebuild {name}=={version}: "
                      f"{output.strip()[-300:] or 'no output captured'}")
        return ok

    def _dequeue(self, name, requeue=False):
        """Take a package out of the queue, or move it to the back of it."""
        entries = [entry for entry in self.queue if entry[0] == name]
        self.queue = [entry for entry in self.queue if entry[0] != name]
        if requeue:
            self.queue += entries
        self._save_queue()

    def _save_queue(self):
        """Persist what is left, so that an interruption loses only the current build."""
        try:
            if self.queue:
                with open(self.flag_path, 'w') as fh:
                    fh.write(format_flag(self.queue))
            else:
                os.remove(self.flag_path)
        except OSError:
            pass

    def _log(self, line):
        self.state['log'].append(line)
        del self.state['log'][:-KEPT_LINES]
        print(line)

    def _emit(self, event, data):
        """Tell any connected dashboard what the rebuild is doing.

        Recorded as well as sent. A page that loads mid-rebuild replays these to
        build the log the live listeners already have, so every line is worded by
        the browser in the reader's language instead of arriving as English text.
        """
        self.state['events'].append(dict(data, kind=event))
        del self.state['events'][:-KEPT_LINES]
        self.send(event, data)


def _is_incompatible(name):
    """Whether an installed package still holds code built for another CPU."""
    return any(found == name for found, _, _ in incompatible_dists())
