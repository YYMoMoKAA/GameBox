"""单个崩铁任务的 Qt 后台调用；没有队列或通用执行框架。"""
from concurrent.futures import ThreadPoolExecutor
from PySide6.QtCore import QObject, Signal, Slot, QTimer, Qt
from games import starrail as sr
from games import starrail_close
from pathlib import Path
from .data import (read_snapshot, read_history, has_active_worker, LABELS, worker_state, save_game_close,
                   read_summary_scope, confirm_summary_scope)


class Session(QObject):
    changed = Signal()
    logged = Signal(str)
    snapshot_ready = Signal(object)
    history_ready = Signal(object)
    completed = Signal(int, int, str, object, object)

    def __init__(self, parent=None, *, allow_execution=True):
        super().__init__(parent)
        self.allow_execution = allow_execution
        self.pending_kind = None
        self.revision = self._job_id = 0
        self.closed = False
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='starrail-cli')
        self.pending = False
        self.busy = False
        self.remote_busy = True  # 查询之前不能假定上游空闲。
        self.observed_execution = False  # 已观察到的外部占用，只有成功的空闲复核才能清除。
        self.run_id = None
        self.entry_process = None
        self.cli = None
        self.message = '待命 · 请先检查三月七状态'
        self.status = None
        self.not_launched = False
        self.phase = 'idle'
        self.stop_requested = False
        self.stop_acknowledged = False
        self.queued_stop = None
        self.control_error = ''
        self.last_result = None
        self.review_feedback = None
        self.game_close = None
        self.summary_scope = None
        self.review_target = None
        self.completed.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)

    def _submit(self, kind, function):
        if self.pending or self.closed:
            return False
        self._job_id += 1
        token, revision = self._job_id, self.revision
        self.pending_kind = kind
        self.pending = True
        self.changed.emit()
        try:
            future = self.pool.submit(function)
        except RuntimeError as exc:
            if kind != 'review':
                raise
            self.pending, self.pending_kind = False, None
            self.review_feedback = ('读取请求未提交', str(exc))
            self.changed.emit()
            return False
        def done(future):
            try:
                value, error = future.result(), None
            except Exception as exc:
                value, error = None, str(exc)
            if not self.closed:
                self.completed.emit(token, revision, kind, value, error)
        future.add_done_callback(done)
        return True

    @staticmethod
    def _read_status(cli):
        check = sr.query_status(cli)
        worker_active = check.ok and check.data.get('active_run') is None and has_active_worker(cli)
        return check, worker_active

    def query(self, cli, *, after_run=False):
        return self._submit('finish_query' if after_run else 'query', lambda: self._read_status(cli))

    def history(self, cli, *, archive=True):
        return self._submit('history', lambda: read_history(cli) if archive else read_history(cli, archive=False))

    def start(self, cli, task='routine', *, close_game=True):
        if type(close_game) is not bool:
            raise ValueError('自动关闭游戏偏好必须为布尔值')
        if not self.allow_execution or self.busy or self.pending or self.remote_busy or task != 'routine':
            return False
        self.busy = True
        self.run_id = None
        self.cli = cli
        self.not_launched = False
        self.phase = 'starting'
        self.stop_requested = self.stop_acknowledged = False
        self.control_error = ''
        self.last_result = None
        self.review_feedback = None
        self.summary_scope = None
        self.game_close = dict(enabled=close_game, status='waiting' if close_game else 'disabled',
                               reason='等待本次正常结束' if close_game else '用户选择保留游戏')
        self.message = '启动前复核 · 如出现 UAC 请本人确认'
        def launch():
            # 查询失败发生在启动调用之前，可以明确认定本次未启动。
            try:
                check, worker_active = self._read_status(cli)
                if not check.ok:
                    return ('blocked', check.error or '上游查询失败')
                if check.data.get('active_run') is not None:
                    return ('blocked', '已有上游任务，本窗口不接管')
                if worker_active:
                    return ('blocked', '检测到尚在运行的三月七 worker，禁止重复启动')
                already_admin = check.data.get('is_admin')
                if type(already_admin) is not bool:
                    return ('blocked', '三月七状态未返回有效的权限信息')
                if not check.data.get('first_run_completed') or not check.data.get('game_path_exists'):
                    return ('blocked', '首次确认未完成或游戏路径无效')
                path = check.data.get('game_path')
                self.game_close['path'] = str(Path(path).resolve()) if path and not check.data.get('cloud_game_enable') else None
                if self.game_close['path']:
                    self.summary_scope = read_summary_scope(cli)
            except Exception as exc:
                return ('blocked', str(exc))
            try:
                return ('started', sr.start_task(cli, task, already_admin=already_admin))
            except (OSError, ValueError) as exc:
                # 路径校验或直接创建管理员进程失败，均未提交任务。
                return ('blocked', str(exc))
        self._submit('start', launch)
        return True

    def poll(self, *, review=False):
        if self.run_id and self.busy:
            cli, run_id = self.cli, self.run_id
            if review:
                if self.pending or self.closed:
                    return False
                self.review_target = (cli, run_id)
                return self._submit('review', lambda: read_snapshot(cli, run_id, archive=False))

            def read():
                snapshot = read_snapshot(cli, run_id)
                if self.game_close is not None:
                    if snapshot.get('run_id') == run_id and self.summary_scope:
                        if read_summary_scope(cli) != self.summary_scope:
                            self.summary_scope = None
                        elif not snapshot.get('terminal') or snapshot.get('worker') != 'exited':
                            # 本次记录未齐时仍可显示同账号的已确认结果，暂不归档归属。
                            snapshot['summary_scope'] = self.summary_scope
                        elif scope := confirm_summary_scope(cli, snapshot, self.summary_scope):
                            self.game_close['summary_scope'] = scope
                            snapshot['summary_scope'] = scope
                            if self.game_close['enabled'] and snapshot['state'] == 'upstream_success':
                                try:
                                    save_game_close(cli, run_id, self.game_close)
                                except (OSError, ValueError) as exc:
                                    snapshot['archive_warning'] = f'无法保存本次运行归属：{exc}'
                    self.game_close = starrail_close.follow(cli, run_id, snapshot, self.game_close,
                        stopped=self.stop_requested, worker_state=worker_state,
                        may_close=lambda: (not self.stop_requested and not self.closed and self.allow_execution
                                           and snapshot.get('summary_scope') is not None
                                           and read_summary_scope(cli) == snapshot['summary_scope']))
                    try:
                        save_game_close(cli, run_id, self.game_close)
                    except (OSError, ValueError) as exc:
                        self.game_close['save_error'] = str(exc)
                        snapshot['archive_warning'] = (snapshot.get('archive_warning', '') +
                            f'\n本次游戏关闭记录未保存：{exc}').strip()
                    snapshot['game_close'] = dict(self.game_close)
                return snapshot
            return self._submit('poll', read)
        return False

    @property
    def can_stop(self):
        return (self.allow_execution and self.busy and bool(self.run_id)
                and (not self.pending or self.pending_kind in ('poll', 'review'))
                and not self.queued_stop and not self.stop_acknowledged)

    def stop(self):
        if not self.can_stop:
            return False
        self.stop_requested = True
        self.phase = 'stopping'
        self.control_error = ''
        self.message = '停止请求中 · 等待回执和实际终态'
        cli, run_id = self.cli, self.run_id
        if self.pending:
            self.queued_stop = (cli, run_id)
            self.message = '停止已排队 · 等待本次状态读取返回'
            self.changed.emit()
            return True
        return self._submit('stop', lambda: sr.request_control(cli, run_id, 'stop'))

    @Slot(int, int, str, object, object)
    def _receive(self, token, revision, kind, value, error):
        if token != self._job_id or self.closed or not self.pending:
            return
        self.pending = False
        self.pending_kind = None
        if revision != self.revision:
            self.changed.emit()
            return
        if kind == 'review':
            # 只报告读到的证据。会话结束、保护和收尾仍由独立的定时观察处理。
            if error or not value or value.get('record_unreadable'):
                self.review_feedback = ('仍无法读取记录', error or (value or {}).get('error') or '')
            elif value.get('run_id') != self.review_target[1] or value.get('task') != 'routine':
                self.review_feedback = ('无法重新判定', '运行编号或任务不匹配')
            else:
                state = value.get('daily_state', value['state'])
                detail = value.get('daily_reason') or value.get('error') or ''
                if state == 'unknown':
                    note = '已重新读取，仍缺少可信终态'
                else:
                    note = '已重新读取，记录显示' + LABELS.get(state, '状态未知')
                if value.get('worker') != 'exited':
                    note += ' · worker 退出未确认'
                self.review_feedback = (note, detail)
        elif kind in ('query', 'finish_query'):
            check, worker_active = value if not error else (None, False)
            if check and check.ok:
                self.status = check.data
                self.remote_busy = worker_active or check.data.get('active_run') is not None
                self.observed_execution = self.remote_busy
                if worker_active:
                    note = '检测到尚在运行的三月七 worker，禁止重复启动'
                else:
                    note = '上游有活动任务，本窗口不会接管' if self.remote_busy else '上游空闲'
            else:
                self.remote_busy = True
                self.status = None
                note = f'查询失败：{error or check.error}；可查看上游日志'
            self.logged.emit(note)
            if kind == 'finish_query':
                self.message += '；' + note
                self.history(self.cli)
            else:
                self.message = note
        elif error:
            if kind == 'history':
                self.logged.emit(f'历史刷新失败：{error}；任务结果保留')
            else:
                self.phase = 'unknown' if self.busy else 'idle'
                if kind == 'stop':
                    self.control_error = error
                self.message = f'结果未知：{error}'
                self.logged.emit(self.message)
        elif kind == 'history':
            self.history_ready.emit(value)
        elif kind == 'start':
            outcome, result = value
            if outcome == 'blocked':
                self.not_launched = True
                self.busy = False
                self.remote_busy = True
                self.phase = 'idle'
                self.message = f'本次未启动：{result}'
                self.logged.emit(self.message)
            else:
                try:
                    self.run_id = sr.extract_run_id(result.data)
                except ValueError:
                    self.phase = 'unknown'
                    self.message = '启动结果未知；禁止重复启动，请核对上游' + (f'；{result.error}' if result.error else '')
                else:
                    if result.returncode == 5 and result.data.get('status') == 'not_started':
                        self.busy = False
                        self.remote_busy = True
                        self.phase = 'idle'
                        self.message = '未启动：UAC 未获授权'
                    else:
                        self.entry_process = result.process
                        self.phase = 'starting'
                        self.message = ('管理员进程已创建 · 等待真实运行记录' if self.entry_process is not None
                                        else '已收到启动回执 · 等待真实运行记录')
                        self.timer.start()
                        QTimer.singleShot(0, self.poll)
                self.logged.emit(f'{self.message}；run ID：{self.run_id or "未取得"}')
        elif kind == 'poll':
            if value.get('run_id') != self.run_id or (value.get('task') not in (None, 'routine')):
                value = dict(value, run_id=self.run_id, state='unknown', terminal=False,
                             worker='unknown', record_unreadable=False, daily_state='unknown',
                             daily_reason='记录不属于当前 routine，继续等待', log='',
                             error='记录不属于当前 routine，继续等待')
            if self.review_feedback and value['state'] != 'unknown':
                self.review_feedback = None
            self.last_result = value
            self.snapshot_ready.emit(value)
            if value['terminal'] and value['state'] != 'unknown' and value['worker'] == 'exited':
                self.busy = False
                self.entry_process = None
                self.remote_busy = True  # 上游空闲仍需单独查询。
                self.status = None
                self.timer.stop()
                self.phase = 'finished'
                self.message = f'{LABELS[value.get("daily_state", value["state"])]} · worker 已退出'
                if value.get('game_close'):
                    self.message += '；游戏关闭：' + value['game_close']['reason']
                self.logged.emit(self.message)
                # 只读取上游刚写入的真实历史，不生成伪造结果文件。
                self.query(self.cli, after_run=True)
            else:
                if value['state'] == 'unknown':
                    self.phase = 'unknown'
                    self.message = '结果未知 · 保留占用并继续只读观察'
                    if self.entry_process is not None:
                        code = self.entry_process.poll()
                        if code is not None:
                            self.message += f'；启动进程已退出（{code}），缺少可信终态'
                elif value['terminal']:
                    self.phase = 'stopping' if self.stop_requested else 'running'
                    self.message = '已有终态记录 · 等待确认 worker 退出'
                elif self.stop_requested:
                    self.phase = 'stopping'
                    self.message = ('停止请求未确认 · 上游仍在运行；' + self.control_error
                                    if self.control_error else '停止中 · 等待实际终态和 worker 退出')
                else:
                    self.phase = 'running'
                    self.message = '运行中 · 跟踪当前 run ID'
        elif kind == 'stop':
            acknowledged = (isinstance(value.data, dict) and value.data.get('acknowledged') is True
                            and value.data.get('run_id') == self.run_id and value.data.get('action') == 'stop')
            self.stop_acknowledged = value.ok and acknowledged
            self.control_error = '' if self.stop_acknowledged else (value.error or '上游尚未确认请求')
            self.message = '停止请求已回执 · 尚未确认任务停止' if self.stop_acknowledged else '停止请求未确认 · 继续只读跟踪；' + self.control_error
            self.logged.emit(self.message)
            QTimer.singleShot(0, self.poll)
        if kind in ('poll', 'review') and self.queued_stop:
            target = self.queued_stop
            self.queued_stop = None
            if self.busy and target == (self.cli, self.run_id):
                cli, run_id = target
                self._submit('stop', lambda: sr.request_control(cli, run_id, 'stop'))
        self.changed.emit()

    @property
    def operation_pending(self):
        return self.pending and self.pending_kind not in ('query', 'finish_query', 'history', 'observe', 'poll', 'review')

    def shutdown(self):
        self.closed = True
        self.revision += 1
        self.timer.stop()
        self.pool.shutdown(wait=False, cancel_futures=True)
