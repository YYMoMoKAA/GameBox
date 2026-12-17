"""M9A 原 GUI 的异步启动请求观察，不冒充上游任务状态。"""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, Signal, Slot, QTimer, Qt
from games import m9a, m9a_result
from games import task_switches


class M9ASession(QObject):
    changed = Signal()
    result_ready = Signal(object)
    completed = Signal(int, int, str, object, object)
    progress = Signal(str)
    today_ready = Signal(int, object, object)

    def __init__(self, parent=None, *, allow_execution=True, store=m9a.STORE, plans=None):
        super().__init__(parent)
        self.pending_kind = None
        self.revision = self._job_id = 0
        self.closed = False
        self.allow_execution, self.store = allow_execution, store
        self.plans = plans
        self.pending = self.busy = False
        self.profile = self.launch = self.record = None
        self._today_future = None
        self.message = 'M9A · 请先检查已保存配置'
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='m9a-cli')
        self.completed.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self.progress.connect(self._progress, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        try:
            self.record = m9a.active_request(store)
            self.busy = self.record is not None
            if self.busy:
                self.message = '存在未核对请求 · 禁止重复启动，请在上游核实结束'
        except (OSError, ValueError, KeyError):
            self.busy = True
            self.message = '本地占用记录异常 · 禁止启动，请核对记录'

    def _submit(self, kind, function):
        if self.pending or self.closed:
            return False
        self._job_id += 1
        token, revision = self._job_id, self.revision
        self.pending_kind = kind
        self.pending = True
        if kind != 'poll':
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

    def query(self, executable, instance):
        if self.busy:
            return False
        self.profile = None
        return self._submit('query', lambda: self._profile(executable, instance))

    def _profile(self, executable, instance):
        if self.plans is not None:
            task_switches.first_m9a_instance(executable, instance)
            plan = self.plans.selected()
            if plan:
                return m9a.inspect_profile(executable, instance, switches=plan['switches'])
        return m9a.inspect_profile(executable, instance)

    def switch_guard(self, executable, instance):
        task_switches.first_m9a_instance(executable, instance)
        if m9a.active_request(self.store) or m9a.related_processes(executable):
            raise RuntimeError('请结束 M9A 任务并关闭上游 GUI 后再操作方案')

    def _start(self, profile, close_mumu, quit_m9a):
        if self.plans is not None:
            executable, instance = profile.executable, profile.instance
            if self._profile(executable, instance) != profile:
                raise ValueError('M9A 方案或上游配置已变化，请重新检查后启动')
            def target(switches):
                change = task_switches.m9a_change(executable, instance, switches)
                if m9a.inspect_profile(executable, instance, switches=switches) != profile:
                    raise ValueError('M9A 方案或上游配置已变化，请重新检查后启动')
                return change

            applied = self.plans.apply(target, lambda: self.switch_guard(executable, instance),
                                       validate=lambda: m9a.inspect_profile(executable, instance))
            if applied is not None:
                profile = applied
        return m9a.start(profile, self.store, close_mumu=close_mumu, quit_m9a=quit_m9a,
                         progress=self.progress.emit)

    def read_today(self, executable, instance, request):
        if self.closed:
            return
        if self._today_future is not None:
            self._today_future.cancel()

        def done(future):
            if future.cancelled():
                return
            try:
                value, error = future.result(), None
            except Exception as exc:
                value, error = None, str(exc)
            if not self.closed:
                self.today_ready.emit(request, value, error)

        self._today_future = self.pool.submit(m9a_result.read_today, executable, instance, self.store)
        self._today_future.add_done_callback(done)

    def start(self, *, close_mumu=True, quit_m9a=True):
        if not self.allow_execution or self.pending or self.busy or not self.profile:
            return False
        if self.profile.start_blocker:
            self.message = self.profile.start_blocker
            self.changed.emit()
            return False
        if close_mumu and not quit_m9a:
            self.message = '保留 M9A 时不能安全自动关闭 MuMu，请关闭 MuMu 自动关闭开关或启用 M9A 自动退出'
            self.changed.emit()
            return False
        self.busy = True
        self.message = '正在检查/准备 MuMu · 就绪后才提交 M9A'
        profile = self.profile
        return self._submit('start', lambda: self._start(profile, close_mumu, quit_m9a))

    @Slot(str)
    def _progress(self, message):
        if self.pending and self.busy:
            self.message = message
            self.changed.emit()

    def poll(self):
        if self.launch and self.busy:
            return self._submit('poll', lambda: m9a.observe(self.launch, self.store,
                                auto_cleanup=self.allow_execution, progress=self.progress.emit))
        return False

    @property
    def can_release(self):
        return bool(self.allow_execution and self.busy and not self.pending and self.record and (
            self.launch is None or (self.record.get('session_status') in ('ended', 'unknown') and (
                self.record.get('exit_code') is not None or self.record.get('entry_verified') is False))))

    @property
    def can_close_mumu(self):
        return (self.can_release and bool(self.record.get('mumu_target'))
                and self.record.get('entry_verified') is not False
                and self.record.get('emulator_shutdown', {}).get('status') not in ('stopped', 'already_stopped'))

    def release(self):
        if not self.can_release:
            return False
        request_id = self.record['request_id']
        return self._submit('release', lambda: m9a.release_after_confirmation(request_id, self.store))

    def close_mumu(self):
        if not self.can_release or self.record.get('entry_verified') is False:
            return False
        if self.launch:
            try:
                if self.launch.process.poll() is None:
                    raise RuntimeError('本次入口仍在，禁止关闭 MuMu')
            except (OSError, RuntimeError) as exc:
                self.message = f'本次入口未确认退出，禁止关闭 MuMu · {exc}'
                self.changed.emit()
                return False
        request_id = self.record['request_id']
        return self._submit('close_mumu', lambda: m9a.close_after_confirmation(request_id, self.store))

    @Slot(int, int, str, object, object)
    def _receive(self, token, revision, kind, value, error):
        if token != self._job_id or self.closed or not self.pending:
            return
        self.pending = False
        self.pending_kind = None
        if revision != self.revision:
            self.changed.emit()
            return
        if error:
            self.message = f'M9A：{error}'
            if kind == 'start':
                try:
                    self.record = m9a.active_request(self.store)
                    self.busy = self.record is not None
                except (OSError, ValueError, KeyError):
                    self.busy = True
            if kind == 'query':
                self.profile = None
        elif kind == 'query':
            self.profile = value
            self.message = value.start_blocker or f'M9A {value.version} · 上游恢复配置已检查，连接未验证'
        elif kind == 'start':
            self.launch = value
            self.record = value.record
            self.message = '启动请求已发出 · 任务状态未知，停止请使用上游 GUI'
            if not value.record.get('quit_m9a', True):
                self.message += ' · 保留M9A窗口；请在上游查看任务，关闭窗口后人工确认解除保护'
            self.timer.start()
            QTimer.singleShot(0, self.poll)
        elif kind == 'poll':
            self.record = value
            self.message = value.get('diagnostic') or value['process']
            status = value.get('session_status')
            end_reason = value.get('execution_end', {}).get('reason', '')
            if status == 'ended':
                shutdown = value.get('emulator_shutdown', {})
                self.message = '执行会话已结束 · ' + m9a.outcome_label(value) + ' · ' + shutdown.get('reason', '请人工核对结束处理')
                if value.get('diagnostic'):
                    self.message += ' · ' + value['diagnostic']
                if value.get('error'):
                    self.message += ' · ' + value['error']
                self.timer.stop()
                if not value.get('quit_m9a', True):
                    self.message += ' · 保留窗口模式：请人工确认上游已结束以解除保护'
                if value.get('protection_released'):
                    self.busy = False
                    self.launch = self.profile = None
                    self.message += ' · 本次保护已解除，请重新检查配置后启动'
                elif value.get('quit_m9a', True):
                    self.message += ' · 可复核上游后解除本地保护'
            elif status == 'waiting_agents':
                self.message = ' · '.join(filter(None, (end_reason or value['process'], value.get('diagnostic'), value.get('error'))))
            elif value['exit_code'] is not None or value.get('entry_verified') is False:
                self.timer.stop()
                self.message = ' · '.join(filter(None, (self.message, end_reason, '请人工复核后解除本地保护')))
            elif not value.get('quit_m9a', True):
                self.message += ' · 保留M9A窗口；关闭后需人工核对保护，不自动关闭MuMu'
        elif kind == 'close_mumu':
            self.record = value
            if self.launch:
                self.launch.record = value
            self.timer.stop()
            session = '会话已结束' if value.get('session_status') == 'ended' else '执行占用未确认'
            self.message = session + ' · ' + m9a.outcome_label(value) + ' · MuMu：' + value['emulator_shutdown']['reason'] + '；核对后可确认上游已结束并解除保护'
        elif kind == 'release':
            self.record = value
            self.busy = False
            self.launch = self.profile = None
            self.timer.stop()
            self.message = '已按人工确认解除本地保护 · ' + m9a.outcome_label(value) + '，请重新检查配置'
        if self.record:
            self.result_ready.emit(self.record)
        self.changed.emit()

    @property
    def operation_pending(self):
        return self.pending and self.pending_kind not in ('query', 'history', 'review_start', 'observe', 'poll')

    def shutdown(self):
        self.closed = True
        self.revision += 1
        self.timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
