"""Observe the owned MaaEnd batch without blocking Qt or sending process controls."""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, QTimer, Signal
from games import maaend


class MaaEndSession(QObject):
    changed = Signal()

    def __init__(self, store, parent=None, *, allow_execution=True):
        super().__init__(parent)
        self.cli = maaend.Daily(store)
        self.allow_execution = allow_execution
        self.closed = False
        self.job = None
        self.pending_kind = None
        self.start_error = ''
        self.message = (self.cli.record or {}).get('error') or '等待执行'
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='maaend')
        self.timer = QTimer(self)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self.observe)

    @property
    def busy(self):
        return self.cli.protected or self.cli.process is not None

    @property
    def pending(self):
        return self.job is not None

    @property
    def operation_pending(self):
        return self.pending_kind in ('start', 'recover')

    @property
    def stop_note(self):
        record = self.cli.record or {}
        if record.get('exit_code') is not None:
            return 'MaaEnd 已退出，请查看历史与诊断'
        if self.cli.process is None:
            return '等待确认 MaaEnd 运行状态'
        return self.cli.profile.stop_note if self.cli.profile else maaend.STOP_NOTE

    def submit(self, kind, action, *args):
        self.job = self.pool.submit(action, *args)
        self.pending_kind = kind
        self.timer.start()
        if kind != 'poll':
            self.changed.emit()

    def start(self, executable, launcher):
        if self.closed or not self.allow_execution or self.pending or self.busy:
            return False
        self.cli.stop_requested = False
        self.start_error = ''
        self.message = '正在核对 MaaEnd 实例和执行占用'
        self.submit('start', self.cli.start, executable, launcher)
        return True

    def stop(self):
        if self.allow_execution and (self.cli.process is not None or self.pending_kind == 'start'):
            self.cli.stop_requested = True
            self.message = self.stop_note
            self.changed.emit()
            return True
        return False

    def recover(self, executable):
        if self.allow_execution and not self.pending and self.cli.protected and self.cli.process is None:
            try:
                self.submit('recover', self.cli.recover, executable)
            except RuntimeError as exc:
                self.message = str(exc)
                return False
            return True
        return False

    def observe(self):
        if self.job is not None:
            if not self.job.done():
                if (self.cli.record or {}).get('game_close', {}).get('status') == 'closing' and self.message != '正在关闭游戏':
                    self.message = '正在关闭游戏'
                    self.changed.emit()
                return
            job, kind = self.job, self.pending_kind
            self.job = self.pending_kind = None
            try:
                job.result()
            except Exception as exc:
                self.message = str(exc) or 'MaaEnd 执行状态无法核实'
                if kind == 'start':
                    self.start_error = self.message
                if self.cli.protected and self.cli.process is None:
                    self.cli.record = dict(self.cli.record or {}, state='unknown', error=self.message)
            else:
                record = self.cli.record or {}
                self.message = (record.get('release_wait') or
                                (self.stop_note if self.cli.process and self.cli.stop_requested else None) or
                                record.get('error') or {
                                    'running': 'MaaEnd 正在执行日常', 'starting': '等待 MaaEnd 运行记录',
                                    'success': 'MaaEnd 日常执行完成',
                                }.get(record.get('state'), '等待人工复核'))
            self.changed.emit()
        elif self.cli.process is not None:
            self.submit('poll', self.cli.poll, lambda: not self.closed)
        else:
            self.timer.stop()

    def shutdown(self):
        self.closed = True
        self.timer.stop()
        if self.job is not None:
            self.job.add_done_callback(lambda _: self.cli.close())
        else:
            self.cli.close()
        self.pool.shutdown(wait=False, cancel_futures=True)
