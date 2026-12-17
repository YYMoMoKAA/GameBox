"""绝区零后台会话，复用单飞操作队列观察 CLI 及只读复核遗留保护。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from PySide6.QtCore import QObject, Signal, Slot, Qt, QTimer
from config import load_zzz_settings
from games import task_switches, zzz_support as zzz, zzz_cli


class ZZZSession(QObject):
    changed = Signal()
    recovery_ready = Signal(object)
    completed = Signal(int, int, str, object, object)

    def __init__(self, parent=None, *, allow_execution=True, store=zzz.STORE, plans=None):
        super().__init__(parent)
        self.pending_kind = None
        self.revision = self._job_id = 0
        self.closed = False
        self.allow_execution, self.store = allow_execution, store
        self.plans = plans
        self.installation = zzz.Installation(store=store)
        self.cli = zzz_cli.Daily(store)
        self.pending = False
        self.request_protected = self.legacy_request_guard
        self.execution_protected = False
        self.observed_occupied = False
        self.occupancy_unknown = False
        self.start_error = None
        self.manual_feedback = None
        self.occupancy_feedback = None
        self.message = '存在旧服务或请求保护，请人工核对' if self.legacy_service_guard or self.request_protected else '待执行'
        if self.cli.protected:
            self.message = (self.cli.record or {}).get('session_wait', 'CLI 请求身份无法核对，保留执行保护')
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='zzz-cli')
        self.completed.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(2500)
        self.timer.timeout.connect(self.poll)
        if self.legacy_service_guard:
            QTimer.singleShot(0, self.poll)

    def _submit(self, kind, function):
        if self.pending or self.closed:
            return False
        self._job_id += 1
        token, revision = self._job_id, self.revision
        self.pending_kind = kind
        self.pending = True
        self.changed.emit()
        def done(future):
            try:
                value, error = future.result(), None
            except Exception as exc:
                value, error = None, str(exc)
            if not self.closed:
                self.completed.emit(token, revision, kind, value, error)
        try:
            future = self.pool.submit(function)
        except RuntimeError as exc:
            self.completed.emit(token, revision, kind, None, str(exc))
        else:
            future.add_done_callback(done)
        return True

    @property
    def legacy_service_guard(self):
        try:
            return zzz.legacy_service_guard(self.store)
        except OSError:
            return True

    @property
    def legacy_request_guard(self):
        try:
            return zzz.legacy_request_guard(self.store)
        except (OSError, ValueError, zzz.AdapterError):
            return True

    @property
    def busy(self):
        return (self.request_protected or self.legacy_request_guard or self.execution_protected
                or self.observed_occupied or self.cli.protected)

    @busy.setter
    def busy(self, value):
        self.execution_protected = bool(value)

    @property
    def can_start(self):
        return (self.allow_execution and not self.operation_pending and not self.busy
                and not self.legacy_service_guard and not self.occupancy_unknown)

    def start(self, root, python, *, close_game=True):
        if not self.can_start or self.pending:
            return False
        self.start_error = None
        self.manual_feedback = None
        self.cli.launch_attempted = False
        self.message = '核对上游实例及现有进程 · Windows 可能请求提权'
        return self._submit('cli_start', lambda: self._start(root, python, close_game))

    def switch_guard(self, root, python):
        if self.cli.protected or zzz.cli_lock(self.store).exists():
            raise RuntimeError('绝区零执行保护尚未释放')
        try:
            self.cli._check_exclusive(installation=zzz.Installation(root, python, self.store))
        except zzz.AdapterError as exc:
            raise RuntimeError(f'请结束一条龙任务并关闭上游 GUI 后再操作方案：{exc}') from exc

    def _start(self, root, python, close_game):
        if self.plans is not None:
            self.plans.apply(lambda switches: task_switches.zzz_change(root, python, switches),
                             lambda: self.switch_guard(root, python))
        return self.cli.start(root, python, self.store, close_game=close_game)

    def poll(self):
        if self.cli.process is not None or (self.cli.protected and not self.legacy_service_guard):
            return self._submit('cli_poll', lambda: self.cli.poll(may_close=lambda: self.allow_execution and not self.closed))
        return self._submit('observe', lambda: zzz.inspect_occupancy(self.installation))

    def check_occupancy(self):
        return self._submit('manual_occupancy', lambda: zzz.inspect_occupancy(self.installation))

    @property
    def can_recover(self):
        return self.allow_execution and not self.closed and not self.pending and self.cli.can_recover

    def _check_recovery(self, action, value):
        # 确认前后各读一次，配置损坏时不能拿展示用的默认值去解除保护。
        settings = load_zzz_settings(Path(self.store).with_name('zzz_settings.json'))
        return action(settings['python'], value, configured_root=settings['root'])

    def review_recovery(self, request_id):
        if not self.can_recover or self.cli.record['request_id'] != request_id:
            return False
        self.message = '正在复核原 CLI 退出与执行占用'
        return self._submit('cli_review', lambda: self._check_recovery(self.cli.review_recovery, request_id))

    def recover(self, review):
        if not self.can_recover or self.cli.record['request_id'] != review['request_id']:
            return False
        self.message = '确认后再次复核原 CLI 与执行占用'
        return self._submit('cli_recover', lambda: self._check_recovery(self.cli.recover, review))

    @Slot(int, int, str, object, object)
    def _receive(self, token, revision, kind, value, error):
        if token != self._job_id or self.closed or not self.pending:
            return
        self.pending = False
        self.pending_kind = None
        if revision != self.revision:
            self.changed.emit()
            return
        if kind in ('cli_review', 'cli_recover'):
            self.manual_feedback = (('会话复核失败' if error else
                                     '请确认是否结束原会话' if kind == 'cli_review' else '已结束旧会话'),
                                    error or '')
        if kind == 'cli_review':
            self.message = error or zzz_cli.RECOVERY_REASONS[value['source']]
            self.changed.emit()
            if not error:
                self.recovery_ready.emit(value)
            return
        if kind in ('cli_start', 'cli_poll', 'cli_recover'):
            record = self.cli.record or {}
            if kind == 'cli_start':
                self.start_error = error
            self.message = error or zzz_cli.LABELS.get(record.get('state'), '结果未知')
            if not error:
                detail = record.get('session_wait') or record.get('session_end_reason') or record.get('error')
                if detail:
                    self.message += ' · ' + detail
            if self.cli.process is not None:
                self.timer.start()
            else:
                self.timer.stop()
            if not error and record.get('session_ended'):
                # CLI 结束或人工复核已再次检查当前占用，只清除旧的查询快照。
                self.observed_occupied = self.occupancy_unknown = False
            self.changed.emit()
            return
        self.request_protected = self.legacy_request_guard or self.request_protected
        self.occupancy_unknown = bool(error)
        if not error and value:
            self.request_protected = value['request_guard'] or self.request_protected
            self.observed_occupied = value['occupied']
        # 当前进程清单与请求保护分开；查询失败保留占用，空清单不解除请求保护。
        self.message = error or value['message']
        if kind == 'manual_occupancy':
            self.occupancy_feedback = ('执行占用未知' if error else '占用检查完成', self.message)
        if self.execution_protected:
            self.message += '；既有执行保护保留，请人工核对'
        self.changed.emit()

    @property
    def operation_pending(self):
        return self.pending and self.pending_kind not in ('query', 'history', 'review_start', 'observe', 'poll', 'cli_poll', 'manual_occupancy')

    def shutdown(self):
        if self.closed:
            return
        self.closed = True
        self.revision += 1
        # 关闭 GUI 仅结束观察，绝不停止执行器，保护保留在磁盘。
        self.timer.stop()
        self.pool.submit(self.cli.close)  # 串行释放本窗口句柄，进程继续运行。
        self.pool.shutdown(wait=False)
