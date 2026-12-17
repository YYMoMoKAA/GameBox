"""Bounded recovery for a transient Windows directory entry during fixture teardown."""
from os import name as platform
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import logging

log = logging.getLogger(__name__)
# Observed lifetime ~0.8 ms. Allow four scheduler wakeups with a shared deadline.
DELAYS = (0.001, 0.002, 0.004, 0.008)
BUDGET = sum(DELAYS)


class FixtureDirectory(TemporaryDirectory):
    def cleanup(self):
        try:
            super().cleanup()
        except OSError as error:
            if platform != 'nt' or getattr(error, 'winerror', None) != 145 or not error.filename:
                raise
            root = Path(self.name).resolve()
            target = Path(error.filename).resolve()
            if not target.is_relative_to(root):
                raise
            relative = target.relative_to(root)
            deadline = monotonic() + BUDGET
            for attempt in range(len(DELAYS) + 1):
                try:
                    entries = sorted(str(relative / item.name) for item in target.iterdir())
                except FileNotFoundError:
                    entries = []
                if attempt == 0:
                    note = f'WinError 145 at {relative}, remaining: {entries!r}'
                    error.add_note(note)
                    log.warning(note)
                if not entries:
                    log.warning('Retrying fixture cleanup at %s', relative)
                    super().cleanup()
                    return
                if attempt == len(DELAYS) or monotonic() >= deadline:
                    error.add_note(f'Still present: {entries!r}')
                    raise
                sleep(min(DELAYS[attempt], max(0, deadline - monotonic())))
