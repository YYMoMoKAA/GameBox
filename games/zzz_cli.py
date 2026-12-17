"""启动官方 RuntimeLauncher，跟踪实际提权进程并按本次结果收尾。"""
import ctypes
from ctypes import wintypes as w
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

from . import game_window, zzz_support as zzz, zzz_log


EXE = 'OneDragon-RuntimeLauncher.exe'
GAME_EXE = 'ZenlessZoneZero.exe'
ARGS = ('--onedragon', '--instance', '1')
REQUEST_ID = re.compile(r'[0-9a-f]{32}')
LABELS = dict(zzz_log.STATUS, idle='待执行', starting='等待提权', success='执行结束',
              cancelled='已取消', blocked='未启动')
EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
# CIM uses .NET ticks (year 1), GetProcessTimes uses FILETIME (1601).
DOTNET_FILETIME_OFFSET = 504911232000000000
DOTNET_UNIX_OFFSET = 621355968000000000
RECOVERY_REASONS = {
    'process_handle': 'Windows 已确认原 CLI 进程退出',
    'saved_exit_record': '原观察句柄已记录 CLI 退出，当前未发现该执行器',
    'manual_occupancy_check': '原 CLI 身份或退出证据不足，仅人工确认当前未发现已知执行占用',
}


class ElevationCancelled(zzz.AdapterError):
    pass


class LauncherOccupancy(zzz.AdapterError):
    """额外的官方启动器进程，仍须复核占用。"""

    def __init__(self, message, workers, processes):
        super().__init__(message)
        self.rows = workers
        self.processes = processes
        self.workers = [{key: worker.get(key) for key in ('pid', 'parent', 'created', 'path')}
                        for worker in workers]


class ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ('cbSize', w.DWORD), ('fMask', w.ULONG), ('hwnd', w.HWND),
        ('lpVerb', w.LPCWSTR), ('lpFile', w.LPCWSTR), ('lpParameters', w.LPCWSTR),
        ('lpDirectory', w.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', w.HINSTANCE),
        ('lpIDList', ctypes.c_void_p), ('lpClass', w.LPCWSTR), ('hkeyClass', w.HKEY),
        ('dwHotKey', w.DWORD), ('hIcon', w.HANDLE), ('hProcess', w.HANDLE),
    ]


def _api(library, name, result, *args):
    function = getattr(library, name)
    function.restype, function.argtypes = result, args
    return function


def _version_command(command, executable):
    if not isinstance(command, str) or not command or '\0' in command:
        return False
    argc = ctypes.c_int()
    split = _api(ctypes.windll.shell32, 'CommandLineToArgvW', ctypes.POINTER(w.LPWSTR),
                 w.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    argv = split(command, ctypes.byref(argc))
    if not argv:
        return False
    try:
        return argc.value == 2 and Path(argv[0]) == executable and argv[1] == '--version'
    finally:
        _api(ctypes.windll.kernel32, 'LocalFree', w.HANDLE, w.HANDLE)(argv)


class ElevatedProcess:
    def __init__(self, kernel, handle, executable):
        self.handle = handle
        self.close_handle = _api(kernel, 'CloseHandle', w.BOOL, w.HANDLE)
        self.wait = _api(kernel, 'WaitForSingleObject', w.DWORD, w.HANDLE, w.DWORD)
        self.exit_code = _api(kernel, 'GetExitCodeProcess', w.BOOL, w.HANDLE, ctypes.POINTER(w.DWORD))
        self.get_times = _api(kernel, 'GetProcessTimes', w.BOOL, w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4))
        try:
            get_pid = _api(kernel, 'GetProcessId', w.DWORD, w.HANDLE)
            self.get_image = _api(kernel, 'QueryFullProcessImageNameW', w.BOOL,
                                  w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
            self.pid = get_pid(handle)
            if not self.pid or (executable is not None and self.image() != executable):
                raise zzz.AdapterError('无法确认提权进程为指定官方启动器')
            self.created, _ = self.times()
        except Exception:
            self.close()
            raise

    def image(self):
        image = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(image))
        if not self.get_image(self.handle, 0, image, ctypes.byref(size)) or not image.value:
            raise zzz.AdapterError(f'无法读取 PID {self.pid} 的进程映像（WinError {ctypes.get_last_error()}）')
        return Path(image.value).resolve()

    def times(self):
        created, exited, kernel, user = (w.FILETIME() for _ in range(4))
        if not self.get_times(self.handle, *(ctypes.byref(t) for t in (created, exited, kernel, user))):
            raise ctypes.WinError(ctypes.get_last_error())
        return tuple((t.dwHighDateTime << 32) | t.dwLowDateTime for t in (created, exited))

    def poll(self):
        result = self.wait(self.handle, 0)
        if result == 258:  # WAIT_TIMEOUT
            return None
        code = w.DWORD()
        if result != 0 or not self.exit_code(self.handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        _, exited = self.times()
        if exited < self.created:
            raise zzz.AdapterError('无法确认本次进程退出时间')
        return code.value, exited

    def close(self):
        self.close_handle(self.handle)


def reopen_process(pid, created, executable):
    """返回已关联的观察句柄，或确认该 PID 下没有可关联的原执行器。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    open_process = _api(kernel, 'OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    handle = open_process(0x101000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # ERROR_INVALID_PARAMETER，非零 PID 已不在进程表中。
            return None
        raise ctypes.WinError(error)
    process = ElevatedProcess(kernel, handle, None)
    try:
        if process.pid != pid:
            raise zzz.AdapterError('观察句柄的 PID 与旧记录不匹配')
        exited = process.poll() is not None
        if executable is not None and process.created == created:
            # 启动时已核验映像，退出后的进程对象仍能提供身份和退出时间。
            if not exited and process.image() != executable:
                raise zzz.AdapterError(f'PID {pid} 仍存活，进程映像与旧记录不匹配')
            return process
        if not exited:
            image = process.image()
            if ('onedragon' in image.name.casefold()
                    or (executable is not None and image.is_relative_to(executable.parent))):
                raise zzz.AdapterError(f'PID {pid} 当前是一条龙进程，无法确认执行占用已释放')
    except Exception:
        process.close()
        raise
    process.close()
    return None


def launch_elevated(executable, *, arguments=ARGS):
    if os.name != 'nt':
        raise zzz.AdapterError('官方启动器需要 Windows')
    ole = ctypes.WinDLL('ole32')
    initialize = _api(ole, 'CoInitializeEx', ctypes.c_long, ctypes.c_void_p, w.DWORD)
    if initialize(None, 0x6) < 0:  # STA | COINIT_DISABLE_OLE1DDE
        raise zzz.AdapterError('无法初始化 Windows 提权调用')
    try:
        shell = ctypes.WinDLL('shell32', use_last_error=True)
        execute = _api(shell, 'ShellExecuteExW', w.BOOL, ctypes.POINTER(ShellExecuteInfo))
        info = ShellExecuteInfo(cbSize=ctypes.sizeof(ShellExecuteInfo), fMask=0x40 | 0x100 | 0x400,
                                lpVerb='runas', lpFile=str(executable),
                                lpParameters=subprocess.list2cmdline(arguments), lpDirectory=str(executable.parent),
                                nShow=1)
        if not execute(ctypes.byref(info)):
            error = ctypes.get_last_error()
            if error == 1223:
                raise ElevationCancelled('已取消 Windows 提权')
            raise ctypes.WinError(error)
        if not info.hProcess:
            raise zzz.AdapterError('Windows 未返回提权进程句柄，无法关联执行')
        return ElevatedProcess(ctypes.WinDLL('kernel32', use_last_error=True), info.hProcess, executable)
    finally:
        ole.CoUninitialize()


def history(store):
    for path in sorted((store / 'requests').glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
        if REQUEST_ID.fullmatch(path.stem):
            record = zzz._read(path)
            if record.get('request_id') == path.stem:
                yield _recovered_record(store, record)


def log_path(store, record):
    key = record.get('request_id', '')
    return store / 'requests' / (key + '.log') if REQUEST_ID.fullmatch(key) else None


def _time(ticks):
    return (EPOCH + timedelta(microseconds=ticks // 10)).astimezone()


def _recovery_marker(store, request_id):
    return store / 'recoveries' / (request_id + '.lock')


def _recovered_record(store, record):
    marker = _recovery_marker(store, record['request_id'])
    if not marker.is_file():
        return record
    receipt = zzz._read(marker.with_suffix('.json'))
    if (zzz._read(marker).get('request_id') != record['request_id']
            or receipt.get('request_id') != record['request_id']
            or receipt.get('source') not in RECOVERY_REASONS):
        raise zzz.AdapterError('旧会话恢复记录不匹配')
    result = dict(record, recovery=receipt, session_ended=True, queue_eligible=False,
                  session_end_reason=RECOVERY_REASONS[receipt['source']])
    if result.get('state') not in ('stopped', 'failed'):
        result['state'] = 'unknown'
    if (closing := result.get('game_close')) and closing.get('status') in ('waiting', 'closing'):
        result['game_close'] = dict(closing, status='unknown' if closing['status'] == 'closing' else 'blocked',
                                    reason='复核只结束旧会话，保留游戏')
    result.pop('session_wait', None)
    return result


def _saved_exit(record, created):
    try:
        requested, started, ended = (datetime.fromisoformat(record[k])
                                     for k in ('requested_at', 'started_at', 'ended_at'))
        code = record['exit_code']
        return (all(t.tzinfo is not None for t in (requested, started, ended))
                and requested <= started == _time(created) <= ended
                and type(code) is int and 0 <= code <= 0xffffffff)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return False


def _launcher_path(command):
    if (isinstance(command, list) and tuple(command[1:]) == ARGS and isinstance(command[0], str)):
        path = Path(command[0])
        if path.is_absolute() and path.name.casefold() == EXE.casefold():
            return path.resolve()
    return None


def _replay_result(record):
    pid, created = record.get('pid'), record.get('created_ticks')
    if (type(pid) is not int or not 0 < pid <= 0xffffffff or type(created) is not int
            or created <= 0 or not _saved_exit(record, created)):
        return None
    try:
        executable = _launcher_path(record.get('command'))
        if executable is None:
            return None
        root = executable.parent
        end = datetime.fromisoformat(record['ended_at'])
        rows = zzz_log.LogWindow(root / '.log', historical=True).read(_time(created), end)
        if not zzz_log.matches_launcher(rows, root, pid):
            return None
        # 只恢复当次日志实际报告的项目。当前配置无法证明历史启用范围。
        state, tasks, raw = zzz_log.summarize(rows, include_disabled=True)
        if state and (state != 'success' or record['exit_code'] == 0):
            state, error = zzz_log.daily_result(rows, state)
            return dict(state=state, error=error, tasks=tasks, log_tail=raw[-65_536:])
    except (OSError, ValueError, RuntimeError):
        return None


class Daily:
    def __init__(self, legacy_store):
        self.legacy_store = legacy_store
        self.lock = zzz.cli_lock(legacy_store)
        self.store = self.lock.parent
        self.record = self.process = None
        self.restored_request = None
        self._replayed_results = {}
        try:
            if self.protected:
                self.record = self._protected_record()
                self.restored_request = self.record['request_id']
                if self.record.get('state') in ('starting', 'running'):
                    self.record['state'] = 'unknown'
                self.record['session_wait'] = '原观察句柄已丢失，可复核执行占用后结束会话'
                closing = self.record.get('game_close')
                if isinstance(closing, dict) and closing.get('status') in ('waiting', 'closing'):
                    closing.update(status='unknown', reason='原会话中断，关闭结果未确认')
            else:
                self.record = max(history(self.store), key=lambda record: record.get('requested_at') or '', default=None)
        except (OSError, ValueError, KeyError, TypeError, zzz.AdapterError):
            self.record = None

    @property
    def protected(self):
        return self.lock.exists()

    @staticmethod
    def display_scope_limit(root, record, start, now):
        if not record:
            return 'idle', ''
        if _launcher_path(record.get('command')) != Path(root).resolve() / EXE:
            return 'unknown', '一条龙请求与当前安装目录无法对应'
        try:
            stamp = datetime.fromisoformat(record.get('started_at') or record['requested_at'])
            if stamp.tzinfo is None or stamp > now:
                raise ValueError('无效的运行时间')
        except (KeyError, TypeError, ValueError):
            return 'unknown', '一条龙请求时间无法核实'
        if stamp < start:
            return 'idle', ''
        return None

    @staticmethod
    def result_for_display(root, record, start, now):
        if limit := Daily.display_scope_limit(root, record, start, now):
            return limit
        state = record.get('state', 'unknown')
        reason = record.get('error') or ''
        # 旧记录可同时保存上游成功终态和单项失败。仅在展示时解释旧字段。
        if state == 'success':
            tasks = record.get('tasks') or {}
            if any(result == 'stopped' for result in tasks.values()):
                return 'stopped', '一条龙任务记录显示人工结束'
            failed = [name for name, result in tasks.items() if result == 'failed']
            if failed:
                return 'failed', '上游报告任务失败：' + '、'.join(failed)
            if record.get('session_ended') is not True or record.get('recovery'):
                return 'unknown', '一条龙终态或会话释放未核实'
        if state in ('starting', 'running'):
            return 'unknown', '缺少一条龙本次执行的可信终态'
        if state in ('cancelled', 'blocked'):
            return 'idle', reason
        return state, reason

    @staticmethod
    def archive_review_limit(record):
        key = record.get('request_id')
        if not isinstance(key, str) or not REQUEST_ID.fullmatch(key) or record.get('recovery'):
            return '原请求身份或会话恢复记录无法核实'
        scope = record.get('result_scope')
        if scope is None:
            if record.get('startup_scope'):
                return '仅有启动前范围，缺少可复核的执行结果证据'
            if (record.get('upstream_commit_after') == zzz_log.LEGACY_SCOPE_COMMIT
                    and record.get('upstream_state') == 'success'
                    and record.get('error') == '默认应用组执行范围无法核实'):
                return ''
            return '原请求缺少当次启用应用范围证据'
        enabled = scope.get('enabled') if isinstance(scope, dict) else None
        if (not isinstance(enabled, list) or not enabled or any(type(app) is not str for app in enabled)
                or len(set(enabled)) != len(enabled)
                or any(not isinstance(scope.get(field), str) or not re.fullmatch(r'[0-9a-f]{64}', scope[field])
                       for field in ('fingerprint', 'log_sha256'))):
            return '原请求的应用范围证据不完整'
        return ''

    def review_archived_result(self, request_id):
        if not REQUEST_ID.fullmatch(request_id) or self.process is not None or self.protected:
            raise zzz.AdapterError('原请求或会话状态无法核实')
        record = zzz._read(self.store / 'requests' / (request_id + '.json'))
        if (record.get('request_id') != request_id or record.get('session_ended') is not True
                or record.get('state') != 'unknown' or _recovery_marker(self.store, request_id).exists()):
            raise zzz.AdapterError('原请求身份或会话终态无法核实')
        if limit := self.archive_review_limit(record):
            raise zzz.AdapterError(limit)
        scope = record.get('result_scope')
        executable = _launcher_path(record.get('command'))
        pid, created = record.get('pid'), record.get('created_ticks')
        if (executable is None or type(pid) is not int or pid <= 0 or type(created) is not int
                or created <= 0 or not _saved_exit(record, created)):
            raise zzz.AdapterError('原 CLI 身份或退出记录无法核实')
        try:
            with log_path(self.store, record).open('rb') as stream:
                raw = stream.read(zzz_log.MAX_BYTES + 1)
        except FileNotFoundError as exc:
            raise zzz.AdapterError('找不到本次请求的归档日志') from exc
        if len(raw) > zzz_log.MAX_BYTES or (scope and hashlib.sha256(raw).hexdigest() != scope['log_sha256']):
            raise zzz.AdapterError('归档日志与本次范围证据不匹配')
        if not raw.endswith(b'\n'):
            raise zzz.AdapterError('本次归档日志可能被截断')
        headers = [(match, line) for line in raw.decode('utf-8').splitlines()
                   if (match := zzz_log.HEADER.fullmatch(line))]
        if not scope:
            started = datetime.fromisoformat(record['started_at'])
            ended = datetime.fromisoformat(record['ended_at']).astimezone(started.tzinfo)
            stamps = [match[1] for match, _ in headers]
            if (started.date() != ended.date() or not stamps or stamps != sorted(stamps)
                    or stamps[0] < started.time().isoformat(timespec='milliseconds')
                    or stamps[-1] > ended.time().isoformat(timespec='milliseconds')):
                raise zzz.AdapterError('归档时间不在可核实的原 CLI 运行区间')
        rows = [(match[2], match[3], [line]) for match, line in headers]
        if not zzz_log.matches_launcher(rows, executable.parent, pid):
            raise zzz.AdapterError('归档日志缺少与原 CLI 匹配的进程标记')
        enabled = scope['enabled'] if scope else zzz_log.legacy_archive_scope(rows)
        if not scope and set(record.get('tasks') or {}) != {zzz_log.TASKS[app] for app in enabled}:
            raise zzz.AdapterError('归档中的启用范围与原请求摘要不一致')
        state, _, _ = zzz_log.summarize(rows, enabled)
        if not state or (state == 'success' and record['exit_code'] != 0):
            raise zzz.AdapterError('归档日志缺少一致的执行终态')
        state, reason = zzz_log.daily_result(rows, state, enabled)
        if state == 'unknown':
            raise zzz.AdapterError(reason)
        return request_id, state, reason

    def replay_for_display(self, record):
        """仅供展示，独立于会话记录、执行保护和关窗。"""
        if (record.get('state') != 'unknown' or record.get('session_ended') is not True
                or record.get('tasks') != {} or 'recovery' in record or 'startup_scope' in record):
            return None
        if record.get('session_ended') is not True or 'recovery' in record:
            return None
        key = record.get('request_id')
        if not isinstance(key, str) or not REQUEST_ID.fullmatch(key):
            return None
        if self.protected and (not self.record or self.record['request_id'] == key):
            return None
        if key not in self._replayed_results:
            self._replayed_results[key] = _replay_result(record)
        return self._replayed_results[key]

    def _save(self):
        zzz._write(log_path(self.store, self.record).with_suffix('.json'), self.record)

    def _protected_record(self):
        key = zzz._read(self.lock).get('request_id')
        if not isinstance(key, str) or not REQUEST_ID.fullmatch(key):
            raise zzz.AdapterError('运行编号无效')
        record = zzz._read(self.store / 'requests' / (key + '.json'))
        if record.get('request_id') != key:
            raise zzz.AdapterError('运行编号不匹配')
        return record

    def _release(self):
        if zzz._read(self.lock).get('request_id') != self.record['request_id']:
            raise zzz.AdapterError('本次运行保护已变化')
        self.lock.unlink()

    def _check_exclusive(self, pid=None, *, installation=None, parent_pid=None, extra_image=None):
        installation = installation or self.installation
        if (zzz.legacy_service_guard(installation.store) or zzz.legacy_request_guard(installation.store)):
            raise zzz.AdapterError('HTTP 服务或请求保护仍在，不能确认 CLI 独占执行')
        snapshot = zzz.system_snapshot(parent_pid=parent_pid) if parent_pid else zzz.system_snapshot()
        workers = zzz.other_workers(snapshot['processes'], installation, pid, extra_image)
        if parent_pid:
            workers += [p for p in snapshot['processes'] if p.get('parent') == parent_pid and p not in workers
                        and (p.get('name', '').casefold() != GAME_EXE.casefold()
                             or Path(p.get('path') or '').name.casefold() != GAME_EXE.casefold())]
        if workers or snapshot['listeners']:
            details = [f'{p.get("name", "进程")} PID {p.get("pid", "未知")}' for p in workers]
            details += [f'23001 监听 PID {p.get("pid", "未知")}' for p in snapshot['listeners']]
            message = '仍有执行占用或进程身份未核验：' + '、'.join(details)
            if not snapshot['listeners'] and all(p.get('name', '').casefold() == EXE.casefold() for p in workers):
                raise LauncherOccupancy(message, workers, snapshot['processes'])
            raise zzz.AdapterError(message)

    @property
    def can_recover(self):
        return (self.protected and self.process is None and self.record is not None
                and self.record['request_id'] == self.restored_request)

    def review_recovery(self, python, request_id, *, configured_root=None):
        """只读复核原执行身份与当前占用，供确认前后使用。"""
        if not self.can_recover:
            raise zzz.AdapterError('没有可复核的旧 CLI 请求记录')
        record = self._protected_record()
        if record['request_id'] != request_id:
            raise zzz.AdapterError('本次 CLI 保护已变化')
        pid, created, command = (record.get(k) for k in ('pid', 'created_ticks', 'command'))
        if pid is not None and (type(pid) is not int or not 0 < pid <= 0xffffffff):
            raise zzz.AdapterError('旧请求中的 CLI PID 无效，保留保护')
        created = created if type(created) is int and created > 0 else None
        executable = _launcher_path(command)
        review = dict(request_id=request_id, source='manual_occupancy_check')
        process = reopen_process(pid, created, executable) if pid is not None else None
        if process is not None:
            try:
                exit_info = process.poll()
                if exit_info is None:
                    raise zzz.AdapterError(f'原一条龙 CLI 仍在运行（PID {pid}），请等待其退出')
                review.update(source='process_handle', ended_at=_time(exit_info[1]).isoformat(), exit_code=exit_info[0])
            finally:
                process.close()
        elif pid is not None and created is not None and executable is not None and _saved_exit(record, created):
            review.update(source='saved_exit_record', ended_at=record['ended_at'], exit_code=record['exit_code'])
        root = executable.parent if executable is not None else zzz.DEFAULT_ROOT
        if 'worker_image' in record:
            hint = record['worker_image']
            if not isinstance(hint, str) or not Path(hint).is_absolute():
                raise zzz.AdapterError('原会话执行器映像记录无效，保留保护')
            if Path(hint).resolve() != Path(hint):
                raise zzz.AdapterError('原会话执行器路径已重定向，保留保护')
        else:
            if python is None or (configured_root is not None and Path(configured_root).resolve() != Path(root).resolve()):
                raise zzz.AdapterError('旧记录缺少解释器身份且原设置无法核对，请恢复原安装绑定后复核')
            hint = python
        original = zzz.Installation(root, hint, self.legacy_store)
        review['worker_image'] = str(original.worker_image())
        current_image = None
        if configured_root is not None or python is not None:
            current_image = zzz.Installation(configured_root or root, python, self.legacy_store).worker_image()
        self._check_exclusive(installation=original, parent_pid=pid, extra_image=current_image)
        if zzz._read(self.lock).get('request_id') != request_id:
            raise zzz.AdapterError('核对期间，本次 CLI 保护已变化')
        return review

    def recover(self, python, approved, *, configured_root=None):
        request_id = approved['request_id']
        review = self.review_recovery(python, request_id, configured_root=configured_root)
        # 允许进程对象在确认期间销毁，已确认的原退出证据必须仍一致。
        if review != approved and not (approved['source'] == 'process_handle'
                and dict(approved, source='saved_exit_record') == review):
            raise zzz.AdapterError('确认期间原 CLI 证据变化，请重新复核')
        record = self._protected_record()
        marker = _recovery_marker(self.store, request_id)
        if record['request_id'] != request_id or marker.exists():
            raise zzz.AdapterError('旧 CLI 请求或归档已变化')
        receipt = dict(review, recovered_at=zzz._now(), confirmed_by_user=True,
                       original_exit_verified=review['source'] != 'manual_occupancy_check', queue_eligible=False)
        zzz._write(marker.with_suffix('.json'), receipt)
        # 归档本次锁后才将回执用于界面和历史，原请求 JSON 和日志保持原样。
        if zzz._read(self.lock).get('request_id') != request_id:
            raise zzz.AdapterError('归档前旧 CLI 保护已变化')
        self.lock.rename(marker)
        self.record = _recovered_record(self.store, record)
        return self.record

    def start(self, root, python, legacy_store, *, close_game=True):
        self.launch_attempted = False
        root = Path(root).resolve()
        executable = (root / EXE).resolve()
        if executable.parent != root or not executable.is_file():
            raise zzz.AdapterError('未找到指定目录的官方 RuntimeLauncher')
        image = zzz.Installation(root, python, legacy_store).worker_image()
        self.installation = zzz.Installation(root, image, legacy_store)
        self._check_exclusive()
        profile = zzz.read_profile(root)
        enabled = profile.get('enabled')
        if (profile.get('instance_run') not in ('全部实例', '仅运行当前')
                or not isinstance(enabled, list) or not enabled
                or any(not isinstance(app, str) or not app for app in enabled)
                or profile.get('group_known') is not True
                or not re.fullmatch(r'[0-9a-f]{64}', str(profile.get('fingerprint')))):
            raise zzz.AdapterError('实例 1 或默认日常组无法确认')
        commit = zzz.upstream_commit(root)
        key = uuid.uuid4().hex
        zzz._exclusive(self.lock, {'request_id': key})
        self.record = dict(request_id=key, requested_at=zzz._now(), command=[str(executable), *ARGS],
                           startup_scope=dict(instance=1, enabled=list(enabled), fingerprint=profile['fingerprint']),
                           worker_image=str(image), upstream_commit_before=commit, state='starting', tasks={}, error='',
                           game_close=dict(enabled=close_game, status='waiting' if close_game else 'disabled'))
        self.conflict = ''
        try:
            self._save()
        except OSError as exc:
            self._release()
            self.record = None
            raise zzz.AdapterError(f'无法保存启动范围，未启动 CLI：{exc}') from exc
        try:
            self.window = zzz_log.LogWindow(root / '.log')
            self._check_exclusive()
        except Exception as exc:
            self.record.update(state='blocked', error=str(exc))
            self._keep_game('日常未启动')
            self._save()
            self._release()
            return self.record
        self.profile = profile
        try:
            self.launch_attempted = True
            self.process = launch_elevated(executable)
        except ElevationCancelled as exc:
            self.record.update(state='cancelled', error=str(exc))
            self._keep_game('日常未启动')
            self._save()
            self._release()
            return self.record
        except Exception as exc:
            self.record.update(state='unknown', error=str(exc))
            self._keep_game('无法确认本次提权进程')
        else:
            self.record.update(state='starting', pid=self.process.pid, created_ticks=self.process.created,
                               started_at=_time(self.process.created).isoformat())
        self._save()
        return self.record

    def _verified_version_queries(self, observation, exit_info):
        # CIM reports UTC .NET ticks with microsecond precision; the held handle uses FILETIME.
        parent = self.process
        executable = self.installation.root / EXE
        created = parent.created + DOTNET_FILETIME_OFFSET
        limit = (exit_info[1] + DOTNET_FILETIME_OFFSET if exit_info else
                 time.time_ns() // 100 + DOTNET_UNIX_OFFSET)
        known = self.record.get('version_queries', [])
        if exit_info is None:
            parents = [row for row in observation.processes if row.get('pid') == parent.pid]
            if (len(parents) != 1 or Path(parents[0].get('path') or '') != executable
                    or parents[0].get('created') != str(created // 10 * 10)
                    or parent.poll() is not None):
                return False
        for row, identity in zip(observation.rows, observation.workers):
            stamp = row.get('created') or ''
            if (type(row.get('pid')) is not int or row['pid'] <= 0 or row['pid'] == parent.pid
                    or row.get('parent') != parent.pid or Path(row.get('path') or '') != executable
                    or not isinstance(stamp, str) or not re.fullmatch(r'[0-9]{18}', stamp)
                    or not created <= int(stamp) <= limit
                    or not _version_command(row.get('command'), executable)
                    or (exit_info is not None and identity not in known)):
                return False
        for identity in observation.workers:
            if identity not in known:
                known.append(identity)
        self.record['version_queries'] = known
        return True

    def _keep_game(self, reason):
        closing = self.record['game_close']
        if closing['status'] == 'waiting':
            closing.update(status='blocked', reason=reason)

    def _capture_game(self):
        closing = self.record['game_close']
        if closing['status'] != 'waiting' or 'target' in closing:
            return
        path = self.profile.get('game_path')
        try:
            if not path or not Path(path).is_absolute():
                raise ValueError('实例 1 未配置可核对的本地游戏路径')
            target = game_window.check_target(path, GAME_EXE)
            if target.get('status') == 'captured' and self.process.poll() is None:
                closing['target'] = target
            elif target.get('status') != 'absent':
                self._keep_game(target.get('reason', '无法关联运行期间的游戏进程'))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self._keep_game(str(exc))

    def _finish_game(self, exit_info, may_close):
        closing = self.record['game_close']
        if closing['status'] != 'waiting':
            return
        target = closing.get('target')
        if not target:
            self._keep_game('运行期间未确认游戏进程身份')
            return
        try:
            fresh = zzz.read_profile(self.installation.root)
            path = fresh.get('game_path')
            if (fresh.get('group_known') is not True or fresh.get('fingerprint') != self.profile['fingerprint']
                    or not path or not Path(path).is_absolute() or Path(path).resolve() != Path(target['path'])):
                raise zzz.AdapterError('上游实例、应用组或游戏路径已变化')
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self._keep_game(str(exc))
            return
        try:
            if (self.process.poll() != exit_info
                    or zzz._read(self.lock).get('request_id') != self.record['request_id']):
                raise zzz.AdapterError('原一条龙进程或本次运行保护复核失败')
            self._check_exclusive(parent_pid=self.process.pid)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            self._keep_game(str(exc))
            return str(exc)
        closing.update(status='closing')
        self._save()  # 先记录本次关闭，再发送一次正常关窗请求。
        if not may_close():
            closing.update(status='blocked', reason='已结束本窗口观察')
            return
        try:
            result = game_window.check_target(target['path'], GAME_EXE, target=target, verify_window=True)
            closing.update(status=result.get('status', 'unknown'), reason=result.get('reason', '关闭结果未确认'))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            closing.update(status='unknown', reason=str(exc))

    def poll(self, *, may_close=lambda: True):
        if self.process is None:
            return self.record
        record = self.record
        record.pop('session_ended', None)
        record.pop('session_end_reason', None)
        try:
            if self.process.pid != record.get('pid') or self.process.created != record.get('created_ticks'):
                raise zzz.AdapterError('进程句柄身份与本次记录不匹配')
            exit_info = self.process.poll()
        except (OSError, zzz.AdapterError) as exc:
            if record.get('state') != 'stopped':
                record['state'] = 'unknown'
            record.update(session_wait='CLI 退出未确认 · ' + str(exc))
            self._keep_game('无法确认本次提权进程')
            self._save()
            return record
        occupancy_error = ''
        query_present = False
        try:
            if exit_info is None:
                self._check_exclusive(self.process.pid)
            else:
                self._check_exclusive(parent_pid=self.process.pid)
        except LauncherOccupancy as exc:
            occupancy_error = str(exc)
            try:
                query_present = self._verified_version_queries(exc, exit_info)
            except (OSError, ValueError, zzz.AdapterError):
                query_present = False
            if not query_present:
                record.setdefault('occupancy_warning', occupancy_error)
                record.setdefault('occupancy_observation', dict(observed_at=zzz._now(), workers=exc.workers))
                self._keep_game('运行期间发现额外的一条龙启动器，无法确认本次独占执行')
        except (OSError, ValueError, subprocess.SubprocessError, zzz.AdapterError) as exc:
            occupancy_error = self.conflict = str(exc)
        end = _time(exit_info[1]) if exit_info is not None else datetime.now().astimezone()
        finished = None
        evidence_error = ''
        incomplete = ''
        raw = ''
        if not self.conflict:
            try:
                rows = self.window.read(_time(self.process.created), end)
                root = self.installation.root
                paths = (root / 'config/one_dragon.yml', root / 'config/01/one_dragon/_group.yml')
                fingerprint = hashlib.sha256(b''.join(p.read_bytes() for p in paths)).hexdigest()
                enabled = self.profile['enabled'] if self.profile['fingerprint'] == fingerprint else ()
                if not enabled:
                    self._keep_game('运行期间上游实例或应用组配置已变化')
            except (OSError, ValueError, zzz.AdapterError) as exc:
                evidence_error = str(exc)
            else:
                try:
                    if record.get('occupancy_warning') and not zzz_log.matches_launcher(rows, root, self.process.pid):
                        # 无法独立归属时保留未知。启动日志可能尚未写完，下一轮仍可核对。
                        finished, record['tasks'], raw = None, {}, ''
                        evidence_error = '共享日志缺少与本次 CLI 匹配的进程标记'
                    else:
                        finished, record['tasks'], raw = zzz_log.summarize(rows, enabled, live=exit_info is None)
                except zzz.AdapterError as exc:
                    self.conflict = str(exc)
                else:
                    try:
                        archive = raw
                        if exit_info is not None and not finished and not evidence_error:
                            if raw:
                                incomplete = zzz_log.incomplete_reason(rows)
                            else:
                                archive, incomplete = zzz_log.startup_archive(rows, root, self.process.pid)
                        if archive:
                            path = log_path(self.store, record)
                            temporary = path.with_suffix('.log.tmp')
                            temporary.write_text(archive, encoding='utf-8', newline='\n')
                            temporary.replace(path)
                    except OSError as exc:
                        evidence_error = '本次日志归档失败 · ' + str(exc)
        error = self.conflict or evidence_error
        if exit_info is None:
            if finished == 'stopped':
                record['state'] = 'stopped'
                self._keep_game('上游报告人工结束，保留游戏')
            elif record.get('state') != 'stopped':
                record['state'] = 'running' if finished else 'starting'
                if error:
                    record['state'] = 'unknown'
            record['error'] = error
            record['session_wait'] = ('上游已报告停止，等待 CLI 进程退出' if record['state'] == 'stopped'
                                      else 'CLI 进程仍在运行') + f'（PID {self.process.pid}）'
            # 持有本次提权进程时，已关联的 CLI 启动日志足以核对目标身份。
            # 上游可能跳过所有应用，不能等应用开始才捕获游戏进程。
            if raw and not error and (not occupancy_error or query_present) and finished not in ('failed', 'stopped'):
                self._capture_game()
        else:
            code, _ = exit_info
            record.update(ended_at=end.isoformat(), exit_code=code)
            try:
                record['upstream_commit_after'] = zzz.upstream_commit(self.installation.root)
            except (OSError, ValueError, subprocess.SubprocessError, zzz.AdapterError):
                record['upstream_commit_after'] = None
            if record.get('state') == 'stopped' or finished == 'stopped':
                record.update(state='stopped', error=error)
            elif error or not finished or (finished == 'success' and code != 0):
                record.update(state='unknown', error=error or incomplete or '进程已退出，缺少一致的 CLI 日志终态')
            else:
                scope = enabled if self.profile.get('group_known') is True else ()
                state, reason = zzz_log.daily_result(rows, finished, scope)
                record.update(state=state, upstream_state=finished, error=reason)
                if scope and raw:
                    record['result_scope'] = dict(enabled=list(scope), fingerprint=fingerprint,
                                                  log_sha256=hashlib.sha256(raw.encode('utf-8')).hexdigest())
            if record['state'] == 'success':
                if not query_present:
                    blocked = self._finish_game(exit_info, may_close)
                    if blocked:
                        occupancy_error = self.conflict = blocked
            else:
                reason = '日常未取得可用于关窗的正常终态'
                self._keep_game(reason)
            if occupancy_error:
                record['session_wait'] = 'CLI 已退出，仍在复核执行占用 · ' + occupancy_error
            else:
                record.pop('session_wait', None)
                record.update(session_ended=True, session_end_reason='原 CLI 已退出，未发现一条龙执行占用')
        if self.conflict:
            record['tasks'] = {}
        elif exit_info is not None:
            record['tasks'] = {name: 'unknown' if state == 'running' else state
                               for name, state in record['tasks'].items()}
        self._save()
        if record.get('session_ended'):
            self._release()
            self.close()
        return record

    def close(self):
        if self.process is not None:
            self.process.close()
            self.process = None
