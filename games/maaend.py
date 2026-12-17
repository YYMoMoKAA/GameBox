"""Own one MXU launch and correlate its batch with MaaFramework callbacks."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import gzip
import json
import os
from pathlib import Path
import re
import uuid
import zlib

from . import endfield_location, game_window, pc_game, upstream_gui, zzz_cli
from .file_access import open_shared_read
from .zzz_support import _exclusive, _write


GAME_EXE = 'Endfield.exe'
CHINA = timezone(timedelta(hours=8))
REQUEST_ID = re.compile(r'[0-9a-f]{32}')
RELATED = ('MaaEnd.exe', 'mxu.exe', 'go-service.exe', 'cpp-algo.exe')
CONFIG = 'config/mxu-MaaEnd.json'
STOP_NOTE = '请在 MaaEnd 中点击停止'
BACKEND = re.compile(r'\[([\d-]+ [\d:]+)\]\[[A-Z]+\]\[mxu_lib::commands::(maa_agent|maa_core|system)\] (.+)')
NATIVE = re.compile(r'\[([\d-]+ [\d:.]+)\]\[[A-Z]+\]\[Px(\d+)\].*?'
                    r'(?:\[msg=Tasker\.Task\.(Starting|Succeeded|Failed)\] \[details=(\{.*\})\]|'
                    r'\[msg=(Node\.Action\.Cancelled)\] \[details=(\{.*\})\]|'
                    r'\[MaaTaskerPostStop\].*?\| enter)')


def _read(path):
    with open_shared_read(path) as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError('MaaEnd 配置或运行记录格式无效')
    return value


def game_day(now):
    return (now.astimezone(CHINA) - timedelta(hours=4)).date()


@dataclass(frozen=True)
class Profile:
    exe: Path
    instance: str
    name: str
    game: Path
    stop_note: str
    expected_count: int
    revision: str
    launcher: Path

    @property
    def arguments(self):
        return ('--autostart', '--instance', self.name, '--quit-after-run')


def _configuration(executable):
    exe = upstream_gui._executable('endfield', executable)
    root = exe.parent
    interface = _read(root / 'interface.json')
    if interface.get('name') != 'MaaEnd' or interface.get('interface_version') != 2:
        raise ValueError('无法核实 MaaEnd PI v2 项目')
    config_path = root / CONFIG
    with open_shared_read(config_path) as stream:
        raw = stream.read()
    config = json.loads(raw)
    if not isinstance(config, dict):
        raise ValueError('MaaEnd 配置格式无效')
    instances = config.get('instances')
    if not isinstance(instances, list) or not instances or not all(isinstance(i, dict) for i in instances):
        raise ValueError('无法核实 MaaEnd 配置列表的第一项')
    target = instances[0]
    wanted = target.get('id')
    if (not isinstance(wanted, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', wanted)
            or sum(i.get('id') == wanted for i in instances) != 1):
        raise ValueError('MaaEnd 首个配置的实例 ID 无效或重复')
    name = target.get('name')
    if (not isinstance(name, str) or not name.strip() or name.startswith('-') or '\x00' in name
            or sum(i.get('name') == name for i in instances) != 1):
        raise ValueError('MaaEnd 首个配置名称无效或重复，无法指定 CLI 实例')
    return exe, raw, config, target


def game_location(executable, legacy):
    _, _, _, target = _configuration(executable)
    return endfield_location.resolve(target, legacy)


def read_profile(executable, launcher):
    exe, raw, config, target = _configuration(executable)
    settings = config.get('settings') or {}
    name = target['name']
    tasks = target.get('tasks') or []
    if not isinstance(tasks, list) or any(not isinstance(t, dict) or type(t.get('enabled')) is not bool
                                         or not isinstance(t.get('taskName'), str) for t in tasks):
        raise ValueError('MaaEnd 实例任务开关无法核实')
    enabled = [t['taskName'] for t in tasks if t['enabled']]
    if any(task == 'CloseGamePC' or task.startswith(('__MXU_KILLPROC', '__MXU_POWER')) for task in enabled):
        raise ValueError(f'「{name}」仍启用会强制关游、结束进程或关机的任务。'
                         '请在 MaaEnd 中关闭这类任务并保存，由游戏盒子负责安全收尾。')
    if (target.get('controllerName') != 'Win32-Front' or target.get('preActions') or target.get('postActions')
            or any(t.startswith('__MXU_') and t != '__MXU_PRETASK__LaunchGamePC' for t in enabled)
            or not any(not t.startswith('__MXU_') for t in enabled)):
        raise ValueError('需使用包含日常任务的 Win32-Front 实例，额外前置或后置命令无法核实')
    path, game = endfield_location.resolve(target, launcher)
    hotkeys = settings.get('hotkeys') or {}
    hotkey = hotkeys.get('stopTasks')
    note = '请在 MaaEnd 中点击停止'
    if isinstance(hotkey, str) and re.fullmatch(r'F(?:[1-9]|1[0-2])', hotkey):
        note += f'，或使用 MaaEnd 的 {hotkey} 快捷键'
    return Profile(exe, target['id'], target['name'], game, note,
                   sum(not t.startswith('__MXU_') for t in enabled), sha256(raw).hexdigest(), path)


def check_idle(executable, *, parent_pid=None):
    root = Path(executable).parent.resolve() if executable else None
    for row in upstream_gui._processes(names=RELATED, parent_pid=parent_pid):
        # MaaEnd installations share the same game. Agent names can also be used by other projects.
        if (parent_pid and row.get('parent') == parent_pid
                or row['name'].casefold() in ('maaend.exe', 'mxu.exe') or not row.get('path') or root is None
                or Path(row['path']).resolve().is_relative_to(root)):
            raise RuntimeError('仍有 MaaEnd、Agent 或身份待核对的执行进程')


def batch(log, instance, started, *, ended=None):
    """Read the single successful submission receipt, independent of telemetry settings."""
    owners, entries, ids = set(), {}, {}
    count = None
    handle = 0
    evidence = []
    for line in log:
        match = BACKEND.fullmatch(line.strip())
        if not match:
            continue
        stamp = datetime.fromisoformat(match[1])
        if stamp < started or (ended is not None and stamp > ended):
            continue
        source, message = match[2], match[3]
        if source == 'maa_core':
            if scope := re.fullmatch(r'maa_create_instance success, instance_id: (\S+)', message):
                owners.add(scope[1])
            if window := re.match(r'ControllerPool (?:miss: creating new controller for|hit:) Win32 \{ handle: (\d+),', message):
                if handle and handle != int(window[1]):
                    raise ValueError('MaaEnd 日志包含多个目标游戏窗口')
                handle = int(window[1])
                evidence.append(line)
            continue
        if source != 'maa_agent':
            continue
        if item := re.fullmatch(r'\[start_tasks\] Preparing task (\d+): entry=(\S+)', message):
            index = int(item[1])
            if count is not None or index in entries:
                raise ValueError('检测到多个 MaaEnd 批次或重复任务位置')
            entries[index] = item[2]
            evidence.append(line)
        elif item := re.fullmatch(r'\[start_tasks\] Task (\d+) submitted successfully, task_id: (\d+)', message):
            index = int(item[1])
            if count is not None or index not in entries or index in ids or int(item[2]) in ids.values():
                raise ValueError('MaaEnd 批次任务编号不一致')
            ids[index] = int(item[2])
            evidence.append(line)
        elif ending := re.fullmatch(r'\[start_tasks\] start_tasks_impl completed successfully, returning (\d+) task_ids', message):
            if count is not None:
                raise ValueError('检测到重复的 MaaEnd 批次回执')
            count = int(ending[1])
            evidence.append(line)
    if owners - {instance}:
        raise ValueError('日志实例与保存的日常实例不同')
    if count is None:
        return {}, handle, evidence
    if owners != {instance} or not count or entries.keys() != ids.keys() or set(ids) != set(range(count)):
        raise ValueError('MaaEnd 批次回执缺少完整的实例或任务 ID')
    return {ids[k]: entries[k] for k in ids}, handle, evidence


class Callbacks:
    def __init__(self, pid, started):
        self.pid = pid
        self.started = started
        self.begin = {}
        self.end = {}
        self.stopped = False
        self.completed_essence = set()
        self.raw = {}
        self.offset = 0
        self.anchor = b''
        self.file_id = None

    def feed(self, lines, *, ended=None):
        owner = f'[Px{self.pid}]'
        for line in lines:
            if owner not in line or not (match := NATIVE.match(line)) or int(match[2]) != self.pid:
                continue
            stamp = datetime.fromisoformat(match[1])
            if stamp < self.started or (ended is not None and stamp > ended):
                continue
            if match[5]:
                event = json.loads(match[6])
                action = event.get('action_details') or {}
                # MaaEnd's completion node deliberately ends just this pipeline via StopTask.
                if (event.get('name') == action.get('name') == 'AutoEssenceOnComplete'
                        and event.get('reason') == 'cancelled' and action.get('action') == 'StopTask'
                        and action.get('success') is True and type(event.get('task_id')) is int):
                    self.completed_essence.add(event['task_id'])
                    self.raw[line] = None
                continue
            if match[3] is None:
                self.stopped = True
                self.raw[line] = None
                continue
            event = json.loads(match[4])
            task, entry, reason = event['task_id'], event['entry'], event.get('reason')
            scope = event.get('uuid')
            if type(task) is not int or task <= 0 or not isinstance(entry, str) or not scope:
                raise ValueError('MaaFramework 回调身份不完整')
            table = self.begin if match[3] == 'Starting' else self.end
            value = (entry, scope, match[3], reason)
            if table.setdefault(task, value) != value:
                raise ValueError('同一任务 ID 出现冲突终态')
            self.raw[line] = None

    def poll_file(self, path, *, ended=None):
        with open_shared_read(path) as stream:
            stat = os.fstat(stream.fileno())
            identity = (stat.st_dev, stat.st_ino)
            if identity != self.file_id or stat.st_size < self.offset:
                self.offset = 0
            elif self.offset:
                stream.seek(self.offset - len(self.anchor))
                if stream.read(len(self.anchor)) != self.anchor:
                    self.offset = 0
            stream.seek(self.offset)
            while self.offset < stat.st_size:
                line = stream.readline(stat.st_size - self.offset)
                if not line.endswith(b'\n'):
                    break  # A shared writer may not have finished the last record.
                self.feed((line.decode('utf-8', errors='replace').strip(),), ended=ended)
                self.offset += len(line)
                self.anchor = line[-64:]
            self.file_id = identity

    def read_rotations(self, folder, ended):
        # Called after process exit. The timestamp in the filename is the rotation time.
        for path in sorted(folder.glob('maafw.bak.*.log.gz')):
            name = path.name.removeprefix('maafw.bak.').removesuffix('.log.gz')
            stamp = datetime.strptime(name, '%Y.%m.%d-%H.%M.%S.%f')
            if stamp < self.started:
                continue
            with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as stream:
                self.feed(stream, ended=ended)

    def outcome(self, expected, count):
        if self.stopped:
            return 'stopped', 'MaaFramework 记录了停止请求'
        if 'CloseGamePC' in expected.values():
            return 'unknown', '本次上游提交了强制关游任务'
        if not expected or len(expected) != count or (self.begin.keys() | self.end.keys()) - expected.keys():
            return 'unknown', '本次日志缺少唯一的批次或包含额外任务'
        scope = set()
        failures = []
        cancelled = []
        for task, (entry, identity, state, reason) in self.end.items():
            start = self.begin.get(task)
            if not start or start[:2] != (entry, identity) or entry != expected[task]:
                return 'unknown', '任务回调和提交记录无法对应'
            scope.add(identity)
            if reason == 'cancelled':
                if state == 'Succeeded' and entry == 'AutoEssenceSchedule' and task in self.completed_essence:
                    continue
                cancelled.append(entry)
                continue
            if state == 'Failed':
                failures.append(f'{entry}：{reason if reason and reason != "failed" else "上游报告任务失败"}')
            elif reason != 'completed':
                return 'unknown', f'{entry}：上游终态原因无法核实'
        if len(scope) > 1:
            return 'unknown', '任务回调来自不同的任务器'
        if failures:
            return 'failed', '；'.join(failures)
        if cancelled:
            return 'unknown', '、'.join(cancelled) + '：任务取消，原因待复核'
        if self.end.keys() != expected.keys():
            missing = [name for task, name in expected.items() if task not in self.end]
            return 'unknown', '缺少任务结果：' + '、'.join(missing)
        return 'success', ''


class Daily:
    def __init__(self, store):
        self.store = Path(store)
        self.lock = self.store / 'active.json'
        self.process = self.profile = self.record = None
        self.callbacks = None
        self.target = None
        self.capture_error = ''
        self.stop_requested = False
        records = self.history()
        self.record = records[0] if records else None
        if self.protected:
            try:
                key = _read(self.lock).get('request_id')
                record = next((item for item in records if item['request_id'] == key), None)
            except (OSError, ValueError):
                record = None
            if not (record and record.get('state') == 'unknown' and record.get('session_ended')):
                self.record = dict(record or {}, state='unknown', error='上次 MaaEnd 观察中断，须先复核占用')
            else:
                self.record = record

    @property
    def protected(self):
        return self.lock.exists()

    def history(self):
        records = []
        for path in sorted(self.store.glob('*.json')):
            if REQUEST_ID.fullmatch(path.stem):
                try:
                    record = _read(path)
                    if isinstance(record, dict) and record.get('request_id') == path.stem:
                        records.append(record)
                except (OSError, ValueError):
                    continue
        return sorted(records, key=lambda item: item.get('requested_at', ''), reverse=True)

    def save(self):
        _write(self.store / f'{self.record["request_id"]}.json', self.record)

    def start(self, executable, launcher):
        self.launch_attempted = False
        if self.protected:
            raise RuntimeError('MaaEnd 存在尚未释放的执行保护')
        self.profile = profile = read_profile(executable, launcher)
        check_idle(profile.exe)
        self.store.mkdir(parents=True, exist_ok=True)
        key = uuid.uuid4().hex
        self.target = None
        self.capture_error = ''
        _exclusive(self.lock, {'request_id': key, 'executable': str(profile.exe)})
        self.record = dict(request_id=key, requested_at=datetime.now(CHINA).isoformat(),
                           instance=profile.name, executable=str(profile.exe), game_path=str(profile.game),
                           state='starting', error='',
                           game_close=dict(status='waiting', enabled=True))
        self.save()
        # Recheck immediately before Windows creates the owned process.
        try:
            check_idle(profile.exe)
            if read_profile(executable, launcher) != profile:
                raise ValueError('MaaEnd 实例在启动前已变化')
        except (OSError, ValueError, RuntimeError) as exc:
            self.record.update(state='failed', error=str(exc), session_ended=True)
            self.save()
            self.release()
            raise
        if self.stop_requested:
            self.record.update(state='stopped', error='已在启动前取消', session_ended=True)
            self.save()
            self.release()
            return
        try:
            self.launch_attempted = True
            self.process = zzz_cli.launch_elevated(profile.exe, arguments=profile.arguments)
        except zzz_cli.ElevationCancelled:
            self.record.update(state='stopped', error='用户取消提权，未启动日常', session_ended=True)
            self.save()
            self.release()
            return
        launched = zzz_cli._time(self.process.created).astimezone()
        self.callbacks = Callbacks(self.process.pid, launched.replace(tzinfo=None))
        self.record.update(started_at=launched.isoformat(), pid=self.process.pid, created_ticks=self.process.created)
        self.save()

    def release(self):
        if _read(self.lock).get('request_id') != self.record.get('request_id'):
            raise RuntimeError('MaaEnd 保护已变化，请人工复核')
        self.lock.unlink()

    def protected_window(self):
        if not self.protected:
            return None
        marker = _read(self.lock)
        key = marker.get('request_id')
        if not isinstance(key, str) or not REQUEST_ID.fullmatch(key):
            raise RuntimeError('终末地保护编号无效，请复核原会话')
        record = _read(self.store / f'{key}.json')
        target = record.get('game_target') or {}
        if (not isinstance(target, dict) or not marker.get('executable')
                or record.get('executable') != marker['executable'] or record.get('request_id') != key):
            raise RuntimeError('原会话记录与保护标记不一致，请核对运行记录')
        path = Path(record.get('game_path') or target.get('path') or '')
        if not path.is_absolute() or path.name.casefold() != GAME_EXE.casefold():
            raise RuntimeError('原会话缺少客户端身份，请先复核会话保护')
        window = pc_game._game_window(path, upstream_gui._processes(names=(GAME_EXE,)))
        if not window:
            raise RuntimeError('会话保护中，原游戏窗口不可用')
        if target:
            if target.get('window') != window.window or target.get('pid') != window.pid:
                raise RuntimeError('原游戏窗口归属已变化，请复核会话保护')
            fresh = game_window.check_target(path, GAME_EXE, bound_window=window.window)
            if fresh.get('status') != 'captured' or any(fresh.get(k) != target.get(k) for k in ('created', 'pid', 'path')):
                raise RuntimeError('原游戏进程身份已变化，请复核会话保护')
        if _read(self.lock) != marker:
            raise RuntimeError('终末地会话保护已变化，请重新打开游戏')
        return window

    def logs(self, ended=None):
        folder = self.profile.exe.parent / 'debug'
        # Tauri rotates at 1 MiB. Previous complete files are needed when a run spans rotation.
        paths = sorted(folder.glob('mxu-tauri*.log'), key=lambda p: (p.stat().st_mtime_ns, p.name))
        backend = []
        for path in paths:
            with open_shared_read(path) as stream:
                data = stream.read(2 * 1024 * 1024)
            if data:
                backend.extend(data[:data.rfind(b'\n')+1].decode('utf-8', errors='replace').splitlines())
        expected, handle, evidence = batch(backend, self.profile.instance,
                                           self.callbacks.started.replace(microsecond=0), ended=ended)
        self.callbacks.poll_file(folder / 'maafw.log', ended=ended)
        if ended is not None:
            self.callbacks.read_rotations(folder, ended)
        if evidence or self.callbacks.raw:
            output = self.store / f'{self.record["request_id"]}.log'
            output.write_text('\n'.join((*evidence, *self.callbacks.raw)) + '\n', encoding='utf-8')
        return expected, handle

    def capture_game(self, handle):
        if not handle or self.target:
            return
        # Query the owner of MaaEnd's actual controller window, not an inferred main window.
        try:
            result = game_window.check_target(self.profile.game, GAME_EXE, bound_window=handle)
        except (OSError, ValueError, RuntimeError) as exc:
            self.capture_error = str(exc)
            return
        if result.get('status') == 'captured':
            self.capture_error = ''
            self.target = result
            self.record['game_target'] = result
        else:
            self.capture_error = result.get('reason', '')

    def poll(self, may_close):
        process = self.process
        if process is None:
            return
        exit_info = process.poll()
        ended = zzz_cli._time(exit_info[1]) if exit_info else None
        expected = {}
        log_error = ''
        try:
            expected, handle = self.logs(ended.replace(tzinfo=None) if ended else None)
            if exit_info is None and expected:
                self.capture_game(handle)
        except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, RuntimeError) as exc:
            log_error = str(exc)
        if exit_info is None:
            if not log_error and any(expected.get(task) == start[0] for task, start in self.callbacks.begin.items()):
                self.record.update(state='running')
            return
        code, _ = exit_info
        self.record.update(exit_code=code, ended_at=ended.isoformat())
        try:
            check_idle(self.profile.exe, parent_pid=process.pid)
        except (OSError, ValueError, RuntimeError) as exc:
            self.record['release_wait'] = str(exc)
            return
        self.record.pop('release_wait', None)
        state, reason = (self.callbacks.outcome(expected, self.profile.expected_count)
                         if not log_error else ('unknown', log_error))
        if state == 'success' and code != 0:
            state, reason = 'unknown', 'MaaEnd 退出与任务成功记录不一致'
        if state == 'success' and self.stop_requested:
            state, reason = 'unknown', '曾请求停止，未取得确认停止的上游终态'
        self.record.update(state=state, error=reason, terminal_window=handle if not log_error else None)
        closing = self.record['game_close']
        if state == 'success' and may_close() and not self.stop_requested and closing['status'] == 'waiting':
            try:
                if _read(self.lock).get('request_id') != self.record['request_id'] or process.poll() != exit_info:
                    raise RuntimeError('MaaEnd 请求或进程身份在收尾前发生变化')
                closing.update(status='closing')
                self.save()
                check_idle(self.profile.exe, parent_pid=process.pid)
                if not may_close() or self.stop_requested:
                    raise RuntimeError('已停止观察或已请求停止')
                target = self.target
                result = game_window.check_target(self.profile.game, GAME_EXE, target=target,
                                                  verify_window=True, bound_window=handle if target else None,
                                                  exit_timeout=20, record_wait=True)
                if not target and result.get('status') != 'absent':
                    reason = self.capture_error or '未取得本次 MaaEnd 的窗口绑定证据'
                    result = dict(status='blocked', reason='运行期间未能核实游戏窗口：' + reason)
                closing.update(result)
            except (OSError, ValueError, RuntimeError) as exc:
                closing.update(status='blocked', reason=str(exc))
        elif closing['status'] == 'waiting':
            closing.update(status='blocked', reason={
                'failed': '任务失败，保留游戏现场', 'stopped': '任务已停止，保留游戏现场',
                'unknown': '结果待复核，未发送关窗请求',
            }.get(state, '已停止观察，未发送关窗请求'))
        self.record['session_ended'] = True
        self.save()
        if state != 'unknown':
            self.release()
        self.close()

    def recover(self, executable):
        if self.process or not self.protected:
            return
        marker = _read(self.lock)
        if marker.get('executable') != str(Path(executable).resolve()):
            raise ValueError('恢复标记与当前 MaaEnd 安装路径不一致')
        key = marker.get('request_id')
        if not isinstance(key, str) or not REQUEST_ID.fullmatch(key):
            raise ValueError('MaaEnd 保护编号无效')
        record = _read(self.store/f'{key}.json')
        if record.get('request_id') != key:
            raise ValueError('MaaEnd 运行记录与保护编号不一致')
        check_idle(executable, parent_pid=record.get('pid'))
        self.record = dict(record, session_ended=True, session_end_reason='已人工确认无 MaaEnd 占用')
        if record.get('state') not in ('success', 'failed', 'stopped', 'unknown'):
            self.record.update(state='unknown', error=record.get('error') or '原结果待复核')
        self.save()
        self.release()

    def close(self):
        if self.process:
            self.process.close()
            self.process = None
