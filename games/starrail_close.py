"""星穹铁道单进程收尾。仅在普通关窗超时后启用用户确认的终止兜底。"""
import ctypes
from ctypes import wintypes as w
from pathlib import Path
import subprocess

from . import game_window, starrail as sr


def check_target(path, *, target=None):
    return game_window.check_target(path, 'StarRail.exe', target=target, verify_window=True,
                                    exit_timeout=8, verify_dispatch=True)


def _terminate_target(path, target, *, recheck):
    path = Path(path).resolve()
    if (path.name.lower() != 'starrail.exe' or not path.is_file()
            or not game_window._has_identity(target, path) or target['pid'] > 0xffffffff):
        raise ValueError('兜底目标身份无效，禁止终止')

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)

    def bind(name, result, *args):
        function = getattr(kernel, name)
        function.restype, function.argtypes = result, args
        return function

    open_process = bind('OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    close_handle = bind('CloseHandle', w.BOOL, w.HANDLE)
    get_pid = bind('GetProcessId', w.DWORD, w.HANDLE)
    get_times = bind('GetProcessTimes', w.BOOL, w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4))
    get_image = bind('QueryFullProcessImageNameW', w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
    wait = bind('WaitForSingleObject', w.DWORD, w.HANDLE, w.DWORD)
    terminate = bind('TerminateProcess', w.BOOL, w.HANDLE, w.UINT)

    def exited(handle, timeout):
        status = wait(handle, timeout)
        if status not in (0, 258):  # WAIT_OBJECT_0, WAIT_TIMEOUT
            raise OSError(f'等待原游戏进程失败（WinError {ctypes.get_last_error()}）')
        return status == 0

    # 查询、终止和等待都针对同一个句柄，不在校验后重新按 PID 查找。
    handle = open_process(0x101001, False, target['pid'])  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION | TERMINATE
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:  # 有效的正 PID 已不存在。
            return dict(status='absent', reason='兜底前原游戏 PID 已不存在')
        raise OSError(f'无法打开原游戏进程以核验并终止（WinError {error}）')
    try:
        if get_pid(handle) != target['pid']:
            raise ValueError('兜底时游戏 PID 不匹配，禁止终止')
        times = [w.FILETIME() for _ in range(4)]
        if not get_times(handle, *(ctypes.byref(value) for value in times)):
            raise OSError(f'无法核验游戏进程创建时间（WinError {ctypes.get_last_error()}）')
        # 原身份快照使用 .NET UTC ticks，Win32 FILETIME 以 1601 年为起点。
        created = ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) + 504911232000000000
        if str(created) != str(target['created']):
            raise ValueError('兜底时游戏进程创建时间不匹配，禁止终止')
        graceful = dict(status='closed', method='graceful', reason='普通关窗后已确认原游戏进程退出')
        if exited(handle, 0):
            return graceful
        image = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(image))
        if not get_image(handle, 0, image, ctypes.byref(size)):
            raise OSError(f'无法核验游戏进程路径（WinError {ctypes.get_last_error()}）')
        if Path(image.value).resolve() != path:
            raise ValueError('兜底时游戏进程路径不匹配，禁止终止')
        recheck()
        if exited(handle, 0):
            return graceful
        if not terminate(handle, 1):
            raise OSError(f'原游戏进程终止请求失败（WinError {ctypes.get_last_error()}）')
        try:
            confirmed = exited(handle, 10000)
        except OSError as exc:
            return dict(status='unknown', reason=f'已请求强制结束，{exc}')
        if not confirmed:
            return dict(status='unknown', reason='已请求强制结束，10 秒内未确认原游戏进程退出')
        return dict(status='closed', method='forced', reason='强制结束后已确认原游戏进程退出')
    finally:
        close_handle(handle)


def follow(cli, run_id, snapshot, context, *, stopped=False, worker_state, may_close=lambda: True):
    """仅当前会话调用。普通关闭及兜底终止各至多一次。"""
    context = dict(context)
    if not context['enabled'] or context.get('attempted'):
        return context
    try:
        if snapshot.get('run_id') != run_id:
            raise ValueError('运行编号不匹配，保留游戏')
        record = sr.read_run_record(cli, run_id)
        if record.state == 'unknown':
            return dict(context, status='waiting', reason='运行记录缺失或结果未知，保留游戏')
        if record.raw is None or not isinstance(record.raw, dict) or record.raw.get('task') != 'routine':
            raise ValueError('缺少本次routine可信记录，保留游戏')
        if stopped:
            return dict(context, status='blocked', reason='用户请求过停止，保留游戏', attempted=True)
        worker = worker_state(record.raw)
        if record.state == 'running':
            if worker == 'alive' and not context.get('target') and context.get('path'):
                found = check_target(context['path'])
                if found.get('status') == 'captured':
                    context['target'] = found
                elif found.get('status') != 'absent':
                    raise ValueError(found.get('reason', '无法核实游戏身份'))
            return context
        if not record.terminal or record.state != 'upstream_success':
            return dict(context, status='blocked', reason='任务未取得可信成功终态，保留游戏', attempted=True)
        if worker != 'exited':
            return dict(context, status='waiting', reason='等待原worker确认退出')
        if snapshot.get('state') != 'upstream_success':
            return dict(context, status='waiting', reason='等待本次成功终态与日志对应')
        if snapshot.get('archive_warning'):
            raise ValueError('本次运行结果未能归档，保留游戏')
        if snapshot.get('close_safety') != '':
            raise ValueError(snapshot.get('close_safety') or '本次运行安全证据未确认，保留游戏')
        if not context.get('target'):
            raise ValueError('运行期间未取得游戏身份快照，不能在任务结束后猜测目标')

        def recheck():
            check = sr.query_status(cli)
            if (not check.ok or not isinstance(check.data, dict) or 'active_run' not in check.data
                    or check.data['active_run'] is not None or check.data.get('cloud_game_enable')):
                raise ValueError('上游状态无法确认、仍有其他任务或为云游戏，保留游戏')
            recent = check.data.get('recent_runs')
            if not isinstance(recent, list) or any(
                    not isinstance(run, dict) or not isinstance(run.get('status'), str)
                    or run['status'] not in sr.STATES or run['status'] == 'running' for run in recent):
                raise ValueError('上游近期任务仍在运行或占用状态未知，保留游戏')
            if str(Path(check.data.get('game_path') or '').resolve()) != context['path']:
                raise ValueError('上游游戏路径变化，保留游戏')
            fresh = sr.read_run_record(cli, run_id)
            if (fresh.state != 'upstream_success' or worker_state(fresh.raw) != 'exited'
                    or any(fresh.raw.get(k) != record.raw.get(k)
                           for k in ('task', 'pid', 'pid_create_time', 'started_at', 'ended_at'))):
                raise ValueError('关闭前本次终态或 worker 复核失败')
            if not may_close():
                raise ValueError('会话已请求停止或结束观察，或账号及游戏日已变化，保留游戏')

        recheck()
        context.update(attempted=True)
        result = check_target(context['path'], target=context['target'])
        status = result.get('status', 'unknown')
        if status == 'unknown' and result.get('close_timed_out') is True:
            fallback = _terminate_target(context['path'], context['target'], recheck=recheck)
            return dict(context, **fallback)
        if status == 'closed':
            context['method'] = 'graceful'
        return dict(context, status=status, reason=result.get('reason', '关闭结果未确认'))
    except (OSError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return dict(context, status='blocked', reason=str(exc), attempted=True)
