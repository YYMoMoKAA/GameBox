"""Open a verified local PC game and wait for its own window."""
from pathlib import Path
import subprocess
import time

from . import open_timing, upstream_gui


HOYOPLAY = '如需安装、更新或修复，请通过 HoYoPlay 处理。'


def _game_window(path, rows, *, launched_pid=None):
    name = path.name
    games = [row for row in rows if row['name'].casefold() == name.casefold()]
    if not games:
        return None
    if len(games) != 1:
        raise RuntimeError(f'发现多个 {name}，无法确认应切换到哪一个')
    row = games[0]
    pid, created, window = row['pid'], row.get('created'), row.get('window')
    if (not row.get('path') or Path(row['path']).resolve() != path
            or type(created) is not int or created <= 0 or (launched_pid is not None and pid != launched_pid)):
        raise RuntimeError(f'{name} PID {pid} 的映像路径或进程身份无法核实')
    if type(window) is not int or window <= 0:
        if launched_pid is None:
            raise RuntimeError(f'{name} PID {pid} 已存在，主窗口尚不可用，请稍后再试')
        return None
    return upstream_gui.Inspection(path, window, pid, created)


def prepare(path, title, *, workers, occupied, recheck_config, progress, timeout, support_hint=HOYOPLAY):
    """Reuse an existing window, or dispatch once after checking for execution occupancy."""
    names = (path.name, *workers)
    reuse = f'已切换到正在运行的{title}'
    progress(f'正在核对{title}游戏进程')
    rows = upstream_gui._processes(names=names)
    if window := _game_window(path, rows):
        return window, reuse
    if occupied(rows):
        raise RuntimeError('检测到上游执行占用或会话保护，只能切换已核实的游戏窗口')

    recheck_config()
    progress(f'正在启动{title}')
    rows = upstream_gui._processes(names=names)
    if window := _game_window(path, rows):
        return window, reuse
    if occupied(rows):
        raise RuntimeError('启动前发现上游执行占用或会话保护，已取消打开请求')
    open_timing.mark('preflight_completed')
    try:
        open_timing.mark('launch_requested')
        process = subprocess.Popen([str(path)], cwd=path.parent)
    except OSError as exc:
        if getattr(exc, 'winerror', None) == 740:
            raise RuntimeError(f'{path.name} 要求管理员权限，请从项目的管理员启动器打开游戏') from exc
        raise RuntimeError(f'Windows 无法启动 {path.name}（{exc}）。{support_hint}') from exc

    open_timing.mark('launch_returned')
    progress(f'等待{title}游戏窗口出现')
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        code = process.poll()
        if code is not None:
            raise RuntimeError(f'{path.name} 在主窗口出现前退出（退出码 {code}）。{support_hint}')
        rows = upstream_gui._processes(names=(path.name,), timeout=min(remaining, 20))
        if window := _game_window(path, rows, launched_pid=process.pid):
            if process.poll() is None:
                return window, f'{title}游戏窗口已打开'
        time.sleep(min(.5, max(0, deadline - time.monotonic())))
    raise TimeoutError(f'等待{title}主窗口超时，请查看任务栏或游戏提示。{support_hint}')
