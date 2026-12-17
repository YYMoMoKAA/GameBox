"""Best-effort local timing for a single manual opening request."""
from contextvars import ContextVar
from datetime import datetime
import json
from time import monotonic_ns
from uuid import uuid4


_current = ContextVar('open_timing', default=None)
MAX_BYTES = 256 * 1024


def mark(stage):
    if timing := _current.get():
        timing.mark(stage)


def process_query_finished(started):
    if timing := _current.get():
        timing.query_count += 1
        timing.query_ns += monotonic_ns() - started


class OpenTiming:
    def __init__(self, path, game, entry):
        self.path = path
        self.game = game
        self.entry = entry
        self.clicked_ns = monotonic_ns()
        self.clicked_at = datetime.now().astimezone().isoformat(timespec='milliseconds')
        self.request_id = uuid4().hex
        self.stages = {'clicked': self.clicked_ns}
        self.query_count = 0
        self.query_ns = 0

    def mark(self, stage):
        self.stages.setdefault(stage, monotonic_ns())

    def run(self, operation, *args, **options):
        token = _current.set(self)
        try:
            self.mark('worker_started')
            result = operation(*args, **options)
            if self.entry == 'upstream':
                self.mark('inspection_returned')
                window = result.pid
            else:
                window = result[0]
            if window:
                self.mark('preflight_completed')
                self.mark('window_verified')
            return result
        finally:
            self.mark('worker_finished')
            _current.reset(token)

    def save(self, result, error=None):
        self.mark('finished')
        if 'launch_requested' in self.stages or 'host_launch_requested' in self.stages:
            mode = 'cold_start'
        elif 'task_restore_requested' in self.stages:
            mode = 'task_restore'
        elif 'window_verified' in self.stages:
            mode = 'window_reuse'
        else:
            mode = 'unknown'
        previous = self.clicked_ns
        stages = {}
        for name, current in self.stages.items():
            stages[name] = {'elapsed_ms': round((current - self.clicked_ns) / 1e6, 3),
                            'since_previous_ms': round((current - previous) / 1e6, 3)}
            previous = current
        record = dict(request_id=self.request_id, clicked_at=self.clicked_at, game=self.game,
                      entry=self.entry, mode=mode, result=result, stages=stages,
                      process_queries={'count': self.query_count, 'elapsed_ms': round(self.query_ns / 1e6, 3)})
        if error is not None:
            record['error_type'] = type(error).__name__
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size >= MAX_BYTES:
                self.path.replace(self.path.with_suffix('.jsonl.1'))
            with self.path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(record, ensure_ascii=False) + chr(10))
        except OSError:
            pass
