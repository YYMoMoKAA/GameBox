"""当前三月七安装目录的只读历史和进程观察，不依赖旧项目。"""
import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
import re
import json
import hashlib
import shutil
import tempfile
from datetime import datetime

from games import starrail as sr
from games.starrail_summary import routine_result, dungeons_from_log, game_day

ARCHIVE_ROOT = Path(__file__).resolve().parents[1]/'.local/starrail_history'


def local_game_account():
    """沿用三月七的 Windows 最近登录 UID，只有单一可识别的客户端才用于汇总。"""
    if os.name != 'nt':
        return None
    import winreg
    accounts = []
    for key in (r'Software\miHoYo\崩坏：星穹铁道', r'Software\Cognosphere\Star Rail'):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
                uid, _ = winreg.QueryValueEx(handle, 'App_LastUserID_h2841727341')
        except FileNotFoundError:
            continue
        except OSError:
            return None
        if type(uid) is int and uid > 0:
            accounts.append(hashlib.sha256(f'{key}:{uid}'.encode()).hexdigest())
        else:
            return None
    return accounts[0] if len(accounts) == 1 else None


def refresh_hour(cli):
    try:
        config = sr.config_path(sr.validate_cli(cli)).read_text(encoding='utf-8-sig')
    except (OSError, ValueError):
        return None
    values = re.findall(r'^refresh_hour[ \t]*:[ \t]*([^#\r\n]*)', config, re.MULTILINE)
    if len(values) != 1 or not re.fullmatch(r'[0-9]{1,2}', values[0].strip()):
        return None
    refresh = int(values[0])
    return refresh if 0 <= refresh <= 23 else None


def read_summary_scope(cli, *, now=None):
    refresh = refresh_hour(cli)
    account = local_game_account() if refresh is not None else None
    if not account:
        return None
    now = now or datetime.now().astimezone()
    return dict(account=account, day=game_day(now, refresh), refresh_hour=refresh, utc_offset=now.strftime('%z'))


def confirm_summary_scope(cli, snapshot, initial):
    if not initial or snapshot.get('worker') != 'exited' or not snapshot.get('terminal'):
        return None
    if not snapshot.get('lock_acquired') or snapshot.get('task') != 'routine':
        return None
    try:
        times = [datetime.fromisoformat(snapshot[field]) for field in ('started_at', 'ended_at')]
    except (KeyError, TypeError, ValueError):
        return None
    if (not all(t.tzinfo is not None and game_day(t.astimezone(), initial['refresh_hour']) == initial['day']
                for t in times) or times[0] > times[1]):
        return None
    return initial if read_summary_scope(cli) == initial else None


def archive_dir(root):
    key = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()[:24]
    return ARCHIVE_ROOT/key


def save_game_close(cli, run_id, context):
    sr._check_run_id(run_id)
    path = archive_dir(sr.validate_cli(cli).parent)/f'{run_id}.close.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(dict(context, run_id=run_id), ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def read_game_close(root, run_id):
    try:
        data = json.loads((archive_dir(root)/f'{run_id}.close.json').read_text(encoding='utf-8'))
        return data if isinstance(data, dict) and data.get('run_id') == run_id else None
    except (OSError, ValueError):
        return None


def history_files(root):
    archived = {p.stem: p for p in archive_dir(root).glob('*.json') if sr.RUN_ID.fullmatch(p.stem)}
    for folder in reversed(sr.run_directories(root)):
        archived.update({p.stem: p for p in folder.glob('*.json') if sr.RUN_ID.fullmatch(p.stem)})
    return archived


def archive_run(root, run_id):
    """仅写本项目归档，不写上游；损坏/错号记录不覆盖已有备份。"""
    source = (sr.run_directory(root, run_id)/f'{run_id}.json').resolve()
    if not source.exists():
        return
    if not source.is_relative_to(root):
        raise ValueError('归档源路径异常')
    raw = source.read_bytes()
    data = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(data, dict) or data.get('run_id') != run_id or data.get('schema') != 1:
        raise ValueError('归档记录格式或编号不匹配')
    dest = archive_dir(root)
    dest.mkdir(parents=True, exist_ok=True)
    path = dest/source.name
    if not path.exists() or path.read_bytes() != raw:
        with tempfile.NamedTemporaryFile(dir=dest, suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
        temporary.replace(path)
    log = source.with_suffix('.log')
    if log.exists():
        if not log.resolve().is_relative_to(root):
            raise ValueError('日志归档源路径异常')
        target = dest/log.name
        if not target.exists() or (target.stat().st_mtime_ns, target.stat().st_size) != (log.stat().st_mtime_ns, log.stat().st_size):
            with tempfile.NamedTemporaryFile(dir=dest, suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
            shutil.copy2(log, temporary)
            temporary.replace(target)

LABELS = {'upstream_success': '上游报告成功', 'running': '运行记录显示运行中',
          'failed': '失败', 'stopped': '已停止', 'blocked': '未执行',
          'interrupted': '被中断', 'aborted': '异常退出', 'not_started': '未启动', 'unknown': '结果未知'}


def safe_text(text):
    return '\n'.join('[私人字段已隐藏]' if re.search(
        r'password|token|secret|api.?key|credential|账号|账户|密码|\bUID\b', line, re.I
    ) else line for line in str(text).splitlines())


def worker_state(record):
    """exited 表示原 worker 已退出；unknown 不可当作已退出。"""
    if os.name != 'nt' or not isinstance(record.get('pid'), int):
        return 'unknown'
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, record['pid'])
    if not handle:
        return 'exited' if ctypes.get_last_error() == 87 else 'unknown'
    try:
        created, end, cpu, user = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
        if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(end), ctypes.byref(cpu), ctypes.byref(user)):
            return 'unknown'
        stamp = ((created.dwHighDateTime << 32) | created.dwLowDateTime) / 10_000_000 - 11644473600
        expected = record.get('pid_create_time')
        if not isinstance(expected, (int, float)):
            return 'unknown'
        if abs(stamp - expected) > 1:
            return 'exited'  # PID 已复用，原 worker 不再存在。
        code = w.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
            return 'unknown'
        return 'alive' if code.value == 259 else 'exited'
    finally:
        kernel.CloseHandle(handle)


def read_snapshot(cli, run_id, *, archive=True):
    result = sr.read_run_record(cli, run_id)
    root = sr.validate_cli(cli).parent
    archive_warning = ''
    if archive:
        try:
            archive_run(root, run_id)
        except (OSError, ValueError) as exc:
            archive_warning = f'本项目归档未更新：{exc}'
    runs = sr.run_directory(root, run_id)
    if not (runs/f'{run_id}.json').exists():
        saved = archive_dir(root)/f'{run_id}.json'
        try:
            result = sr.map_run_record(json.loads(saved.read_text(encoding='utf-8-sig')), run_id)
        except (OSError, ValueError):
            pass
    path = (runs / f'{run_id}.log').resolve()
    live_log = (runs/f'{run_id}.json').is_file() and path.is_file() and path.is_relative_to(root)
    if not path.exists():
        path = (archive_dir(root)/f'{run_id}.log').resolve()
    log = ''
    complete_log = False
    if path.is_relative_to(root) or path.is_relative_to(ARCHIVE_ROOT.resolve()):
        try:
            with path.open('rb') as stream:
                size = path.stat().st_size
                limit = 2 * 1024 * 1024
                stream.seek(max(0, size - limit))
                content = stream.read(limit)
                log = content.decode('utf-8', errors='replace')
                complete_log = 0 < size <= limit and len(content) == size and log.endswith('\n') and '\ufffd' not in log
        except OSError as exc:
            log = f'日志暂不可读：{exc}'
    raw = result.raw if isinstance(result.raw, dict) else {}
    worker = worker_state(raw)
    state = result.state
    error = result.error
    if state == 'running' and worker == 'exited':
        state, error = 'unknown', 'worker 已退出，但运行记录没有可信终态'
    trusted = state != 'unknown' and raw.get('run_id') == run_id
    daily_state, daily_reason = routine_result(log, state, error or '',
        complete=trusted and complete_log)
    if state == 'running' and worker != 'alive' and daily_state == 'running':
        daily_state, daily_reason = 'unknown', '无法核实原 worker 是否仍在执行'
    close_safety = daily_reason if daily_state != 'upstream_success' else ''
    if not live_log or not complete_log or not trusted:
        close_safety = '本次实时运行日志缺失、不完整或无法归属，保留游戏'
    dungeons = dungeons_from_log(log, task=raw.get('task'), trusted=trusted)
    summary_lines = [daily_reason] if daily_reason else []
    for item in dungeons:
        source = f'（{item["source"]}）' if item.get('source') else ''
        summary_lines.append('本次刷本：' + item['name'] + source)
    summary_text = safe_text('\n'.join(summary_lines))
    game_close = read_game_close(root, run_id)
    return {'run_id': run_id, 'state': state, 'error': safe_text(error or ''),
            'record_unreadable': result.raw is None and result.error is not None,
            'verified_failure': (daily_state == 'failed' and trusted and complete_log and live_log
                                 and worker == 'exited' and result.terminal and raw.get('exit_code') != 6 and not archive_warning
                                 and '收到停止指令：' not in log and '任务已按停止指令结束' not in log),
            'daily_state': daily_state, 'daily_reason': safe_text(daily_reason),
            'worker': worker, 'terminal': result.terminal,
            'ended_at': raw.get('ended_at'), 'task': raw.get('task'),
            'started_at': raw.get('started_at'),
            'lock_acquired': raw.get('lock') == 'acquired',
            'exit_code': raw.get('exit_code'), 'log': safe_text('\n'.join(log.splitlines()[-500:])),
            'summary_text': summary_text,
            'dungeons': dungeons, 'archive_warning': safe_text(archive_warning), 'close_safety': close_safety,
            'game_close': game_close, 'summary_scope': (game_close or {}).get('summary_scope'),
            'log_path': str(path)}


def read_history(cli, *, archive=True):
    root = sr.validate_cli(cli).parent
    if any(not folder.resolve().is_relative_to(root) for folder in sr.run_directories(root)):
        raise ValueError('运行记录目录超出安装目录')
    ids = sorted(history_files(root), reverse=True)
    return [read_snapshot(cli, run_id, archive=archive) for run_id in ids]


def has_active_worker(cli):
    """额外核对已有运行记录中的 worker，避免只依赖 active_run。"""
    root = sr.validate_cli(cli, require_config=False).parent
    runs = tuple(folder.resolve() for folder in sr.run_directories(root))
    if any(not folder.is_relative_to(root) for folder in runs):
        raise ValueError('运行记录目录超出安装目录')
    archived = archive_dir(root).resolve()
    if any(marker.exists() for marker in sr.active_markers(root)):
        return True
    for path in (p for folder in (*runs, archived) for p in folder.glob('*.json')):
        if not sr.RUN_ID.fullmatch(path.stem):
            continue
        resolved = path.resolve()
        if not any(resolved.is_relative_to(folder) for folder in (*runs, archived)):
            continue
        try:
            raw = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(raw, dict) or raw.get('schema') != 1 or raw.get('run_id') != path.stem:
                continue
            if raw.get('status') in ('not_started', 'blocked'):
                continue
            if (raw.get('lock') != 'acquired' or type(raw.get('pid')) is not int or raw['pid'] <= 0
                    or type(raw.get('pid_create_time')) not in (float, int)):
                continue
            if worker_state(raw) == 'alive':
                return True  # 不论日期或任务，已确认 worker 存活都应拦截。
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False
