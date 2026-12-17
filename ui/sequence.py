"""轻量队列：仅串联已有会话，不执行游戏或解释上游日志。"""
import json
import subprocess
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import datetime, timedelta, timezone
from PySide6.QtCore import QObject, QTimer, Signal
from config import load_settings, load_m9a_settings, load_zzz_settings
from . import repeat

ORDER = ['1999', 'starrail', 'zzz']
PARTICIPANTS = (*ORDER, 'endfield')
NAMES = {'1999': '1999', 'starrail': '崩铁', 'zzz': '绝区零', 'endfield': '终末地'}


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp.replace(path)


def load_order(path, extra_games=()):
    full_order = [*ORDER, *extra_games]
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(value, list) and all(isinstance(game, str) for game in value):
            if len(value) == len(full_order) and set(value) == set(full_order):
                return value
            if len(value) == len(ORDER) and set(value) == set(ORDER):
                return [*value, *extra_games]
    except (OSError, ValueError):
        pass
    return full_order


def participation_day(now=None):
    china = timezone(timedelta(hours=8))
    return ((now or datetime.now(china)).astimezone(china) - timedelta(hours=5)).date().isoformat()


def read_participation(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict):
            choices = {**{game: data.get(game, True) is not False for game in ORDER},
                       'endfield': data.get('endfield') is True}
            marker = data.get('reset_day')
            return choices, marker if isinstance(marker, str) else None
    except (OSError, ValueError):
        pass
    return dict.fromkeys(PARTICIPANTS, True), None


def load_participation(path):
    return read_participation(path)[0]


def run_record(game, session):
    return (session.last_result if game == 'starrail' else session.record if game == '1999' else session.cli.record) or {}


def run_id(game, record):
    return record.get('run_id' if game == 'starrail' else 'request_id')


def current_run_id(game, session):
    return session.run_id if game == 'starrail' else run_id(game, run_record(game, session))


def daily_succeeded(game, session, record):
    if game == 'starrail':
        return (record.get('daily_state', record.get('state')) == 'upstream_success'
                and record.get('terminal') is True and not session.stop_requested)
    if game == '1999':
        return (record.get('upstream_outcome') == 'succeeded'
                and not record.get('manual_end_confirmed') and not record.get('error'))
    return record.get('state') == 'success' and not record.get('recovery')


def m9a_needs_manual_release(session, key):
    record = session.record or {}
    end = record.get('execution_end') or {}
    return (bool(key) and record.get('request_id') == key and session.busy and not session.pending
            and record.get('entry_verified') is True and type(record.get('exit_code')) is int
            and record.get('upstream_outcome') == 'unknown' and record.get('session_status') == 'ended'
            and end.get('ended') is True and end.get('target_released') is True
            and end.get('source') in ('owned_process_exit+inventory', 'manual_confirmation+inventory'))


def verdict(game, session, key):
    """仅消费当次权威结果，返回 pass/wait/block。"""
    if session.pending:
        return 'wait', '等待后台核验'
    r = run_record(game, session)
    if not r and session.busy:
        return 'wait', '等待本次运行记录'
    if run_id(game, r) != key or not key:
        return 'block', '本次运行身份未确认'
    success = daily_succeeded(game, session, r)
    if game == 'starrail':
        released = (not session.busy and not session.remote_busy and session.entry_process is None
                    and r.get('worker') == 'exited')
        close = r.get('game_close') or {}
        good_close = close.get('enabled') is True and close.get('status') in ('closed', 'absent') and not close.get('save_error')
    elif game == '1999':
        end = r.get('execution_end') or {}
        released = (not session.busy and r.get('protection_released') is True and r.get('entry_verified') is True
                    and r.get('exit_code') == 0 and end.get('ended') is True and end.get('target_released') is True)
        close = r.get('emulator_shutdown') or {}
        good_close = close.get('enabled') is True and close.get('automatic') is True and close.get('status') in ('stopped', 'already_stopped')
    else:
        released = not session.busy and session.cli.process is None and r.get('session_ended') is True
        close = r.get('game_close') or {}
        good_close = close.get('enabled') is True and close.get('status') in ('closed', 'absent')
    if game == '1999' and (r.get('session_evidence') or {}).get('update_handoff'):
        return 'block', r['session_evidence']['reason']
    if game == 'endfield' and r.get('state') == 'unknown' and session.cli.process is None:
        return 'block', r.get('error') or 'MaaEnd 终态待复核'
    if game == '1999' and m9a_needs_manual_release(session, key):
        return 'block', '上游结果待复核，请确认后解除本地保护'
    if session.busy:
        return 'wait', '等待执行器/占用释放；' + session.message
    if not success:
        return 'block', r.get('daily_reason') or r.get('error') or (r.get('session_evidence') or {}).get('reason') or (r.get('task_completion') or {}).get('reason') or '本次未取得可信成功结果'
    if not released:
        return 'block', '执行器、上游空闲或保护释放未确认；' + session.message
    if not good_close:
        return 'block', '自动收尾未通过：' + (close.get('reason') or '关闭禁用或缺少可信关闭证据')
    return 'pass', ''


class QueueCheckError(RuntimeError):
    def __init__(self, game, reason, detail):
        self.caption = f'{NAMES[game]} · {reason}'
        super().__init__(f'{self.caption}：{detail}')


@contextmanager
def checking(game, reason):
    try:
        yield
    except QueueCheckError:
        raise
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        if isinstance(exc, FileNotFoundError) and str(exc).endswith('config.yaml'):
            reason = '上游配置缺失，待复核'
        raise QueueCheckError(game, reason, str(exc)) from exc


def check_idle(settings, sessions, completed=()):
    from games import m9a, maaend, starrail, upstream_gui, zzz_support as zzz
    from .session import Session
    from .data import worker_state
    with checking('1999', '执行占用未确认'):
        m = settings['1999']
        if m9a.active_request(sessions['1999'].store) or m9a.related_processes(m['executable']):
            raise QueueCheckError('1999', '请求或执行占用未释放', 'M9A 请求或执行占用未释放')
    rail = settings['starrail']
    with checking('starrail', '执行占用未确认'):
        check, worker = Session._read_status(rail['cli'])
        if not check or not check.ok or not isinstance(check.data, dict) or 'active_run' not in check.data:
            raise RuntimeError(getattr(check, 'error', None) or '三月七上游空闲状态未确认')
        if worker or check.data['active_run'] is not None:
            raise QueueCheckError('starrail', '上游执行占用未释放', '状态查询发现活动运行或存活 worker')
        # 单游戏已有记录检查只报告已知存活 worker；队列额外阻止未归档或身份不可读的执行器。
        if upstream_gui._processes(names=('March7th Assistant.exe', 'm7a.exe', 'March7th Updater.exe')):
            raise QueueCheckError('starrail', '执行器或更新进程仍在运行', '仍存在三月七执行器或更新交接进程')
        if 'starrail' in completed:
            run_id = sessions['starrail'].run_id
            raw = starrail.read_run_record(settings['starrail']['cli'], run_id).raw
            if (not isinstance(raw, dict) or raw.get('run_id') != run_id
                    or type(raw.get('pid')) is not int or raw['pid'] <= 0
                    or type(raw.get('pid_create_time')) not in (float, int)
                    or worker_state(raw) != 'exited'):
                raise RuntimeError('原三月七 worker 退出身份未确认')
            inventory = zzz.system_snapshot(parent_pid=raw['pid'])
            if any(not isinstance(p, dict) or type(p.get('parent')) is not int for p in inventory['processes']):
                raise RuntimeError('三月七子进程清单不可核实')
            if any(p.get('parent') == raw['pid'] for p in inventory['processes']):
                raise RuntimeError('原三月七 worker 仍有已知子进程，禁止交接')
    with checking('zzz', '执行占用未确认'):
        z = settings['zzz']
        if sessions['zzz'].cli.protected:
            raise RuntimeError('绝区零请求保护仍在')
        sessions['zzz'].cli._check_exclusive(installation=zzz.Installation(z['root'], z['python'], sessions['zzz'].store))
    endfield = settings.get('endfield')
    if endfield:
        if sessions['endfield'].cli.protected:
            raise QueueCheckError('endfield', '会话保护未释放', '终末地会话保护仍在')
        with checking('endfield', '执行占用未确认'):
            record = sessions['endfield'].cli.record or {}
            maaend.check_idle(endfield['executable'], parent_pid=record.get('pid') if 'endfield' in completed else None)


def check_step(folder, settings, sessions, completed, game):
    check_idle(settings, sessions, completed)
    if game is None:
        return
    from games import launch_only, maaend, starrail
    try:
        if game == '1999':
            config = load_m9a_settings(folder / 'm9a_settings.json')
            if config['executable'] != settings[game]['executable']:
                raise RuntimeError('M9A 绑定已变化，请重新启动队列')
            settings[game] = config
        elif game == 'starrail':
            config = load_settings(folder / 'settings.json')
            if config['cli'] != settings[game]['cli']:
                raise RuntimeError('三月七绑定已变化，请重新启动队列')
            starrail.validate_cli(config['cli'], require_worker=True)
        elif game == 'endfield':
            c = settings[game]
            executable = launch_only.load(folder / 'launch_only_upstream.json', game)[game]
            if executable != c['executable']:
                raise RuntimeError('终末地上游绑定已变化，请重新启动队列')
            launcher = launch_only.load(folder / 'launch_only.json', game)[game]
            c['launcher'] = str(maaend.read_profile(c['executable'], launcher).launcher)
    except (ValueError, OSError) as exc:
        return str(exc) or type(exc).__name__


def control_pending(session):
    return session.pending and getattr(session, 'pending_kind', None) not in ('query', 'history', 'observe', 'poll', 'cli_poll', 'finish_query')


def close_failed_game(game, session, key, settings, sessions, completed, permitted):
    from games import game_window, starrail, zzz_support
    from .data import read_snapshot, confirm_summary_scope
    record = run_record(game, session)
    if not key or run_id(game, record) != key or session.busy or control_pending(session):
        raise ValueError('本次失败会话身份或释放未确认')
    checked = (*completed, game)
    check_idle(settings, sessions, checked)
    close = record.get('game_close') or {}
    target = close.get('target')
    window = None
    if game == 'starrail':
        cli = settings[game]['cli']
        fresh = read_snapshot(cli, key, archive=False)
        report = starrail.query_status(cli)
        status = report.data if report.ok else {}
        recent = status.get('recent_runs')
        if ('active_run' not in status or status['active_run'] is not None or not isinstance(recent, list)
                or any(not isinstance(row, dict) or row.get('status') not in starrail.STATES
                       or row['status'] == 'running' for row in recent)):
            raise ValueError('三月七上游空闲未确认')
        if (record.get('archive_warning') or close.get('save_error')
                or fresh.get('daily_state') != 'failed' or not fresh.get('verified_failure')
                or fresh.get('ended_at') != record.get('ended_at') or session.stop_requested
                or session.remote_busy or session.entry_process is not None
                or not confirm_summary_scope(cli, fresh, session.summary_scope)
                or status.get('cloud_game_enable') or not status.get('game_path')
                or Path(status['game_path']).resolve() != Path(close.get('path') or '')):
            raise ValueError('崩铁终态、账号、worker 或本地游戏路径未确认')
        path, exe = close['path'], 'StarRail.exe'
    else:
        if (record.get('state') != 'failed' or record.get('session_ended') is not True
                or record.get('recovery') or not record.get('ended_at') or not record.get('created_ticks')
                or not record.get('pid') or session.cli.protected or session.cli.process is not None):
            raise ValueError('未确认执行中的失败及原执行器退出')
        if game == 'endfield':
            if session.cli.stop_requested:
                raise ValueError('本次曾请求停止')
            target = record.get('game_target')
            window = record.get('terminal_window')
            if not window or not target or window != target.get('window'):
                raise ValueError('本次终态与原游戏窗口绑定未确认')
            path, exe = record['game_path'], 'Endfield.exe'
        elif game == 'zzz':
            session.cli._check_exclusive(parent_pid=record['pid'])
            profile = zzz_support.read_profile(session.cli.installation.root)
            if (profile.get('group_known') is not True or not profile.get('fingerprint')
                    or profile['fingerprint'] != session.cli.profile['fingerprint']):
                raise ValueError('一条龙实例或默认组已变化')
            path, exe = profile['game_path'], 'ZenlessZoneZero.exe'
        else:
            raise ValueError('没有已核实的游戏普通关窗入口')
    if not target or not permitted() or any(s.busy or control_pending(s) for s in sessions.values()):
        raise ValueError('缺少运行期间身份快照或队列已停止')
    result = game_window.check_target(path, exe, target=target, verify_window=True,
                                      verify_dispatch=True, bound_window=window)
    if result.get('status') not in ('closed', 'absent'):
        raise ValueError(result.get('reason') or '原游戏进程退出未确认')
    note = '已正常关闭' if result['status'] == 'closed' else '已确认游戏自然退出'
    try:
        if game == 'zzz':
            session.cli._check_exclusive(parent_pid=record['pid'])
        check_idle(settings, sessions, checked)
    except Exception as exc:
        raise RuntimeError(note + '；释放复核失败：' + str(exc)) from exc
    return note


class Sequence(QObject):
    changed = Signal()
    step_finished = Signal(str)

    def __init__(self, sessions, folder, parent=None, *, confirm_repeat=None):
        super().__init__(parent)
        self.confirm_repeat = confirm_repeat
        self.previous_runs = {}
        self.sessions, self.folder = sessions, Path(folder)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='sequence-check')
        self.check = None
        self.checked = False
        self.active = False
        self.preference = self.folder / 'sequence_preferences.json'
        try:
            self.continue_failed = json.loads(self.preference.read_text(encoding='utf-8')).get('continue_failed') is True
        except (OSError, ValueError, AttributeError):
            self.continue_failed = False
        self.failure_policy = False
        self.order = []
        self.done = []
        self.results = {}
        self.failure_runs = {}
        self.failed = {}
        self.skipped = {}
        self.current = None
        self.stage = 'idle'
        self.key = None
        self.stopping = False
        self.stop_sent = False
        self.block_reason = ''
        self.message = '等待执行'
        self.path = self.folder / 'sequence_state.json'
        if self.path.exists():
            try:
                old = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(old, dict) or type(old.get('active')) is not bool or not isinstance(old.get('message'), str):
                    raise ValueError('队列记录格式无效')
                reason = old.get('block_reason')
                if not old['active'] and isinstance(reason, str):
                    self.block_reason = reason
                    for game, note in (old.get('failed') or {}).items():
                        key = (old.get('failure_runs') or {}).get(game)
                        if game in PARTICIPANTS and isinstance(key, str) and isinstance(note, str):
                            self.failed[game] = note
                            self.failure_runs[game] = key
                self.message = ('旧队列已中断，不自动恢复；请核对各游戏会话' if old['active'] else
                                '等待执行（上次：' + old['message'] + '）')
            except (OSError, ValueError, AttributeError):
                self.message = '旧队列记录无法读取，不自动恢复'
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.tick)

    def persist(self):
        write(self.path, dict(active=self.active, order=self.order, done=self.done, skipped=self.skipped, current=self.current,
                             failed=self.failed, failure_runs=self.failure_runs, results=self.results, stage=self.stage, request=self.key, message=self.message, block_reason=self.block_reason))

    def finish(self, message, *, settle=True):
        self.previous_runs.clear()
        if settle:
            self.settle_participation()
        self.active = False
        self.timer.stop()
        if self.skipped:
            message += '；' + '；'.join(NAMES[g] + ' · ' + reason for g, reason in self.skipped.items())
            self.block_reason = message
            if self.done:
                message += '；已完成：' + '、'.join(NAMES[g] for g in self.done)
        self.results = {g: ('正常完成' if g in self.done else self.skipped.get(g, '尚未执行'))
                        for g in self.order}
        if self.current in self.results and self.current not in self.done and self.current not in self.skipped:
            self.results[self.current] = message
        if self.failed:
            self.results.update(self.failed)
            message += f'；成功 {len(self.done)} 款，执行失败 {len(self.failed)} 款；' + '；'.join(
                NAMES[g] + ' · ' + note for g, note in self.failed.items())
            self.block_reason = message
        self.message = message
        self.stage = 'ended'
        try:
            self.persist()
        except OSError as exc:
            self.message += '；队列记录保存失败：' + str(exc)
        self.changed.emit()

    def previous_run(self, game):
        config = self.settings[game]
        if game == '1999' and 'instance' not in config:
            try:
                config = load_m9a_settings(self.folder / 'm9a_settings.json')
            except (OSError, ValueError):
                return None  # 仍由本步前检处理无效绑定
        with checking(game, '上次日常记录或占用无法核实'):
            return repeat.previous(game, self.sessions[game], config)

    def check_previous(self, game):
        if self.previous_run(game) != self.previous_runs[game]:
            raise QueueCheckError(game, '记录或游戏日已变化，请重新检查并启动', '原确认已失效')

    def start(self, order):
        if self.active or (self.check is not None and not self.check.done()) or any(s.busy or control_pending(s) for s in self.sessions.values()):
            return False
        if not order:
            raise ValueError('请至少勾选一款游戏参与顺序日常')
        if any(game not in PARTICIPANTS or game not in self.sessions for game in order) or len(set(order)) != len(order):
            raise ValueError('执行顺序无效')
        self.block_reason = ''
        self.settings = {}
        for game, load, filename in (('1999', load_m9a_settings, 'm9a_settings.json'),
                                     ('starrail', load_settings, 'settings.json'),
                                     ('zzz', load_zzz_settings, 'zzz_settings.json')):
            with checking(game, '本地路径或绑定需核对'):
                if game in ('1999', 'starrail'):
                    self.settings[game] = load(self.folder / filename, occupancy_only=True)
                else:
                    self.settings[game] = load(self.folder / filename)
        if 'endfield' in self.sessions:
            from games import launch_only
            try:
                executable = launch_only.load(self.folder / 'launch_only_upstream.json', 'endfield')['endfield']
            except (OSError, ValueError):
                executable = ''  # 无绑定时 MaaEnd 全局检查拒绝所有身份未明的相关进程。
            self.settings['endfield'] = dict(executable=executable, launcher='', close_game=True)
        snapshots = {game: self.previous_run(game) for game in order}
        risks = {game: run for game, run in snapshots.items() if run and run.risk}
        if risks:
            if not self.confirm_repeat:
                raise ValueError('上次日常可能已部分执行，需确认后再开始')
            if not self.confirm_repeat(risks):
                return None
            if self.active or any(s.busy or control_pending(s) for s in self.sessions.values()):
                return False
        self.previous_runs = snapshots
        self.results = {}
        self.failed = {}
        self.failure_runs = {}
        self.skipped = {}
        self.failure_policy = self.continue_failed
        self.order, self.done = list(order), []
        self.check = None  # 先前已完成/失败的只读核验不能用于本次队列。
        self.current = self.key = None
        self.stopping = self.stop_sent = False
        self.checked = False
        self.stage, self.active = 'next', True
        self.message = '准备顺序执行'
        try:
            self.persist()  # 任何启动前先保存；失败不调用适配器。
        except OSError:
            self.active = False
            raise
        self.timer.start()
        self.changed.emit()
        return True

    def settle_participation(self):
        if self.current and (self.stage in ('submitted', 'running')
                             or (self.stage == 'prepare' and not self.stopping)):
            self.step_finished.emit(self.current)

    def skip(self, reason):
        # 此前的空闲快照不能证明失败后的环境；先保留原因，再异步复核。
        self.stage = 'verify_skip'
        self.message = NAMES[self.current] + ' · ' + reason + '；复核占用中'
        self.skip_reason = reason
        self.check = self.pool.submit(check_idle, self.settings, self.sessions, tuple(self.done))
        self.persist()
        self.changed.emit()

    def confirm_skip(self):
        if not self.check.done():
            return
        self.check.result()
        self.check = None
        if any(s.busy or control_pending(s) for s in self.sessions.values()):
            raise RuntimeError('会话或控制操作仍有占用')
        reason = self.skip_reason
        self.skipped[self.current] = reason
        self.message = NAMES[self.current] + ' · ' + reason
        self.current = self.key = None
        self.stage = 'next'
        self.persist()
        self.changed.emit()

    def stop(self):
        if self.active:
            self.stopping = True
            if self.current == 'endfield' and not self.stop_sent:
                self.stop_sent = self.sessions['endfield'].stop()
            self.message = '已停止后续调度；等待当前执行释放'
            try:
                self.persist()
            except OSError as exc:
                self.message += '；队列记录保存失败：' + str(exc)
            self.changed.emit()

    def tick(self):
        if not self.active:
            return
        try:
            self.advance()
        except Exception as exc:
            if self.stage == 'failure_close':
                self.failed[self.current] += '；队列暂停：' + str(exc)
            self.block_reason = exc.caption if isinstance(exc, QueueCheckError) else str(exc)
            context = NAMES[self.current] + ' · ' + self.skip_reason + '；' if self.stage == 'verify_skip' else ''
            self.finish('队列中断：' + context + str(exc), settle=False)

    def advance(self):
        if self.stage == 'failure_close':
            if not self.check.done():
                return
            note = self.check.result()
            self.check = None
            self.failed[self.current] += '；' + note
            if not self.stopping:
                self.failed[self.current] += '；占用已释放，队列继续'
                self.current = self.key = None
                self.stage = 'next'
                self.message = note + '；队列继续'
                self.persist()
                self.changed.emit()
                return
        if self.stopping:
            if self.current:
                s = self.sessions[self.current]
                if self.current == 'starrail' and not self.stop_sent and s.can_stop:
                    self.stop_sent = s.stop()
                review = (self.current == 'endfield' and s.cli.process is None and s.cli.protected
                          and (s.cli.record or {}).get('state') == 'unknown' and not s.pending)
                if self.current == '1999' and m9a_needs_manual_release(s, self.key):
                    self.finish('队列已停止；1999 结果待复核，请确认后解除本地保护')
                    return
                if review:
                    self.finish('队列已停止；终末地会话仍需人工复核')
                    return
                if s.busy or s.pending:
                    self.message = ('停止后续执行；请在 M9A 内停止当前任务' if self.current == '1999' else
                                    '停止后续执行；请使用一条龙 F10 停止当前任务' if self.current == 'zzz' else
                                    '停止后续执行；' + s.stop_note if self.current == 'endfield' else
                                    '等待崩铁停止及执行器释放')
                    self.changed.emit()
                    return
            self.finish('队列已停止；未执行的游戏不会启动', settle=self.current not in self.failed)
            return
        if self.stage == 'verify_skip':
            self.confirm_skip()
            return
        if self.stage == 'next':
            if any(s.busy for s in self.sessions.values()):
                self.finish('队列中断：仍有会话占用')
                return
            index = len(self.done) + len(self.skipped) + len(self.failed)
            game = self.order[index] if index < len(self.order) else None
            if any(control_pending(s) for s in self.sessions.values()) or (game and self.sessions[game].pending):
                return  # 历史等只读请求完成后再使用会话，不抢占其单飞通道。
            if self.check is not None:
                if not self.check.done():
                    return
                reason = self.check.result()
                self.check = None
                if game is not None:
                    # 原确认失效优先于单游戏前检失败，不得走“未执行后跳过”。
                    self.check_previous(game)
                if reason:
                    self.current = game
                    self.skip('前检失败，未执行：' + reason)
                    return
                self.checked = True
            if not self.checked:
                self.message = '正在复核日常执行占用'
                self.check = self.pool.submit(check_step, self.folder, self.settings, self.sessions, (*self.done, *self.failed), game)
                self.changed.emit()
                return
            self.checked = False
            if game is None:
                self.finish('日常未全部完成' if self.skipped or self.failed else '全部完成')
                return
            self.current = game
            self.key = None
            self.previous = current_run_id(self.current, self.sessions[self.current])
            self.message = '正在准备 ' + NAMES[self.current]
            self.stage = 'prepare'
            self.persist()
            s, c = self.sessions[self.current], self.settings[self.current]
            if self.current == '1999':
                accepted = s.query(c['executable'], c['instance'])
            elif self.current == 'starrail':
                accepted = s.query(c['cli'])
            elif self.current == 'endfield':
                self.stage = 'submitted'
                accepted = s.start(c['executable'], c['launcher'])
            else:
                self.stage = 'submitted'
                accepted = s.start(c['root'], c['python'], close_game=c['close_game'])
            if not accepted:
                self.finish(NAMES[self.current] + ' · 启动被阻止：' + s.message, settle=False)
            self.changed.emit()
            return
        s, c = self.sessions[self.current], self.settings[self.current]
        if s.pending:
            return
        if self.stage == 'prepare':
            self.check_previous(self.current)
            if self.current == '1999':
                accepted = s.start(close_mumu=c['close_mumu'], quit_m9a=c['quit_m9a'])
            else:
                accepted = s.start(c['cli'], 'routine', close_game=c['close_game'])
            if not accepted:
                if self.current == '1999' and not s.busy and not s.pending and (not s.profile or s.profile.start_blocker):
                    self.skip('前检失败，未执行：' + s.message)
                else:
                    self.finish('启动被阻止：' + s.message)
                return
            self.stage = 'submitted'
            return
        if self.stage == 'submitted':
            self.key = current_run_id(self.current, s)
            if self.current == 'starrail' and getattr(s, 'not_launched', False) and not s.busy and s.entry_process is None:
                self.skip('启动失败，确认未启动：' + s.message)
                return
            if (self.current in ('zzz', 'endfield') and getattr(s, 'start_error', '')
                    and getattr(s.cli, 'launch_attempted', None) is False
                    and not s.busy and s.cli.process is None and not s.cli.protected):
                self.skip('前检失败，未执行：' + s.start_error)
                return
            # 即使极短任务已完成且句柄已释放，也必须取得本次新编号。
            if not self.key or self.key == self.previous:
                self.finish(NAMES[self.current] + ' · 本次启动未确认：' + s.message, settle=False)
                return
            if self.current == 'zzz' and s.cli.record.get('state') == 'blocked' and not s.busy and s.cli.process is None and not s.cli.protected:
                self.skip('前检失败，未执行：' + str(s.cli.record.get('error')))
                return
            self.stage = 'running'
            self.persist()
        state, reason = verdict(self.current, s, self.key)
        if state == 'pass':
            self.done.append(self.current)
            self.step_finished.emit(self.current)
            self.stage = 'next'
            self.persist()
        elif state == 'block' or (s.busy and run_id(self.current, run_record(self.current, s)) == self.key
                                  and run_record(self.current, s).get('state') == 'failed'):
            record = run_record(self.current, s)
            outcome = record.get('upstream_outcome') or record.get('daily_state') or record.get('state')
            kind = '执行失败' if outcome in ('failed', 'upstream_failed') else '暂停'
            owned_failure = (kind == '执行失败' and self.key and run_id(self.current, record) == self.key
                             and not record.get('recovery'))
            if owned_failure:
                prior = (*self.done, *self.failed)
                self.failure_runs[self.current] = self.key
                self.failed[self.current] = '执行失败：' + (record.get('daily_reason') or record.get('error') or reason)
                if s.busy:
                    self.finish('执行器或占用尚未释放，队列暂停', settle=False)
                elif self.failure_policy and self.current != '1999':
                    self.stage = 'failure_close'
                    self.message = NAMES[self.current] + ' · 执行失败，正在核实普通关窗条件'
                    self.persist()
                    self.check = self.pool.submit(close_failed_game, self.current, s, self.key,
                                                  self.settings, self.sessions, prior,
                                                  lambda: self.active and not self.stopping and self.stage == 'failure_close')
                else:
                    note = '1999 缺少游戏级普通关窗入口' if self.failure_policy else '失败后继续已关闭'
                    self.finish('日常未全部完成，队列暂停：' + note, settle=False)
            else:
                self.finish('队列中断：' + NAMES[self.current] + ' · ' + kind + ' · ' + reason)
        else:
            self.message = NAMES[self.current] + ' · ' + reason
        self.changed.emit()

    def interrupt(self):
        if self.active:
            self.finish('启动器关闭，队列中断；不会自动续跑', settle=False)

    def shutdown(self):
        self.interrupt()
        self.pool.shutdown(wait=False, cancel_futures=True)
