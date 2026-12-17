"""识别并打开上游配置窗口，独立于日常执行会话。"""
import ctypes
from ctypes import wintypes as w
from dataclasses import dataclass
import json
import os
from pathlib import Path
from . import open_timing
import re
import subprocess
import time


M9A_GUI = ('m9a.exe', 'mfaavalonia.exe')
STAR_GUI = 'March7th Launcher.exe'
ZZZ_GUI = 'OneDragon-RuntimeLauncher.exe'
LAUNCH_ONLY_GUI = {'arknights': 'MAA.exe', 'endfield': 'MaaEnd.exe'}

UPSTREAM_FILTER = ("Name='m9a.exe' OR Name='MFAAvalonia.exe' OR Name='MaaPiCli.exe' OR "
                   "Name LIKE '%.backupMFA' OR Name LIKE 'March7th %' OR Name='m7a.exe' OR "
                   "Name LIKE 'OneDragon%' OR Name='python.exe' OR Name='pythonw.exe' OR Name='dotnet.exe'")
PROCESS_QUERY = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$filter = "__FILTER__"
$rows = @(Get-CimInstance Win32_Process -Filter $filter | ForEach-Object {
    $window = 0
    try {
        $process = [System.Diagnostics.Process]::GetProcessById($_.ProcessId)
        try { $window = $process.MainWindowHandle.ToInt64() } finally { $process.Dispose() }
    } catch { } # 进程消失或主窗口不可读时，保留该进程并报告缺少窗口。
    @{pid=[int]$_.ProcessId; name=$_.Name; path=$_.ExecutablePath; command=$_.CommandLine
      created=if ($_.CreationDate) { $_.CreationDate.ToFileTimeUtc() } else { $null }
      window=$window; parent=[int]$_.ParentProcessId}
})
ConvertTo-Json -InputObject $rows -Compress
'''


@dataclass(frozen=True)
class Inspection:
    executable: Path
    window: int = 0
    pid: int = 0
    created: int = 0
    reason: str = ''


class InvalidUpstreamPath(ValueError):
    pass


class MissingUpstreamExecutable(FileNotFoundError):
    pass


def _executable(game, configured):
    if not configured.strip() or not Path(configured).is_absolute():
        raise InvalidUpstreamPath('请先填写有效的上游绝对路径')
    source = Path(configured)
    if game == '1999':
        if source.name.casefold() not in M9A_GUI:
            raise ValueError('请选择 M9A 图形界面的 m9a.exe 或 MFAAvalonia.exe')
        target = source
    elif game == 'starrail':
        if source.name.casefold() != 'm7a.exe':
            raise ValueError('请先选择三月七安装目录中的 m7a.exe')
        target = source.parent / STAR_GUI
    elif game == 'zzz':
        target = source / ZZZ_GUI
    elif game in LAUNCH_ONLY_GUI:
        if source.name.casefold() != LAUNCH_ONLY_GUI[game].casefold():
            raise ValueError(f'请选择上游图形界面的 {LAUNCH_ONLY_GUI[game]}')
        target = source
    else:
        raise ValueError('未知的上游工具')
    target = target.parent.resolve() / target.name
    if not target.is_file():
        raise MissingUpstreamExecutable(f'找不到上游图形界面 {target}')
    if target.resolve() != target:
        raise ValueError(f'图形界面入口指向其他文件 {target}')
    return target


def _processes(pid=None, *, names=(), timeout=20, parent_pid=None):
    if pid is not None and (type(pid) is not int or pid <= 0):
        raise ValueError('无效的窗口进程 PID')
    if names and (pid is not None or any(not re.fullmatch(r'[A-Za-z0-9 _.-]+', name) for name in names)):
        raise ValueError('无效的进程名称过滤条件')
    if pid is not None:
        process_filter = f'ProcessId={pid}'
    elif names:
        process_filter = ' OR '.join(f"Name='{name}'" for name in names)
    else:
        process_filter = UPSTREAM_FILTER
    if parent_pid is not None:
        if type(parent_pid) is not int or parent_pid <= 0 or pid is not None:
            raise ValueError('无效的父进程 PID')
        process_filter += f' OR ParentProcessId={parent_pid}'
    query = PROCESS_QUERY.replace('__FILTER__', process_filter)
    started = time.monotonic_ns()
    try:
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', query],
                                capture_output=True, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('核对上游进程超时') from exc
    finally:
        open_timing.process_query_finished(started)
    if result.returncode:
        raise RuntimeError('无法读取上游进程清单，请检查 Windows 权限')
    rows = json.loads(result.stdout.decode('utf-8-sig'))
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get('name'), str)
            or type(row.get('pid')) is not int or row['pid'] <= 0 for row in rows):
        raise ValueError('无法核实上游进程清单')
    return rows


def _related(game, executable, row, image):
    name = row['name'].casefold()
    if game in LAUNCH_ONLY_GUI:
        return name == LAUNCH_ONLY_GUI[game].casefold()
    command = (row.get('command') or '').replace('\\', '/').casefold()
    if game == 'starrail':
        return name in (STAR_GUI.casefold(), 'march7th assistant.exe', 'march7th updater.exe', 'm7a.exe')
    is_python = name in ('python.exe', 'pythonw.exe')
    if game == '1999':
        return (name in (*M9A_GUI, 'maapicli.exe') or name.endswith('.backupmfa')
                or (name == 'dotnet.exe' and 'mfaavalonia.dll' in command)
                or (is_python and (not command or image is None or 'agent/main.py' in command
                                   or image.is_relative_to(executable.parent / 'python'))))
    return (name.startswith('onedragon')
            or (is_python and (not command or image is None or 'zzz_od' in command
                               or 'zzz_worker.py' in command or image.is_relative_to(executable.parent))))


def _inspect_processes(game, executable):
    candidates = []
    blockers = []
    rows = _processes(names=(LAUNCH_ONLY_GUI[game],)) if game in LAUNCH_ONLY_GUI else _processes()
    for row in rows:
        image = Path(row['path']).resolve() if row.get('path') else None
        if not _related(game, executable, row, image):
            continue
        pid = row['pid']
        name = row['name'].casefold()
        gui_image = image == executable or (game == '1999' and name in M9A_GUI
                                            and image == executable.parent / row['name'])
        command = (row.get('command') or '').strip()
        if game == 'zzz':
            # 同一个 EXE 也执行日常，只有无参数的入口可认作标准 GUI。
            gui_image = gui_image and command.strip('"').casefold() in (
                str(executable).casefold(), executable.name.casefold())
        created, window = row.get('created'), row.get('window')
        if gui_image and type(created) is int and created > 0 and type(window) is int and window > 0:
            candidates.append(Inspection(image, window, pid, created))
        else:
            if image is None or (not command and (game == 'zzz' or name in ('python.exe', 'pythonw.exe'))):
                reason = '路径或启动参数不可读，无法排除上游占用'
            elif gui_image:
                reason = '主窗口或进程创建时间无法核实'
            else:
                reason = '无法核实为此安装的图形界面'
            blockers.append(f'{row["name"]} PID {pid} {reason}')
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        return Inspection(executable, reason='找到多个上游主窗口，请从任务栏选择')
    return Inspection(executable, reason='；'.join(blockers))


def inspect(game, configured):
    executable = _executable(game, configured)
    result = _inspect_processes(game, executable)
    if result.pid or result.reason:
        return result
    # 两次查询间给自更新或提权交接留出发现新进程的机会。
    time.sleep(1)
    return _inspect_processes(game, executable)


def activate(target, *, restore_hidden=False):
    """在响应用户点击的窗口线程中核验并切换现有主窗口。"""
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    user = ctypes.WinDLL('user32', use_last_error=True)

    def bind(library, name, result, *args):
        function = getattr(library, name)
        function.restype, function.argtypes = result, args
        return function

    open_process = bind(kernel, 'OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    close_handle = bind(kernel, 'CloseHandle', w.BOOL, w.HANDLE)
    query_image = bind(kernel, 'QueryFullProcessImageNameW', w.BOOL,
                       w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD))
    file_times = bind(kernel, 'GetProcessTimes', w.BOOL, w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4))
    wait = bind(kernel, 'WaitForSingleObject', w.DWORD, w.HANDLE, w.DWORD)
    win_pid = bind(user, 'GetWindowThreadProcessId', w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
    class_name = bind(user, 'GetClassNameW', ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
    foreground = bind(user, 'GetForegroundWindow', w.HWND)
    set_foreground = bind(user, 'SetForegroundWindow', w.BOOL, w.HWND)
    minimized = bind(user, 'IsIconic', w.BOOL, w.HWND)
    show = bind(user, 'ShowWindowAsync', w.BOOL, w.HWND, ctypes.c_int)

    handle = open_process(0x101000, False, target.pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        image = ctypes.create_unicode_buffer(32768)
        size = w.DWORD(len(image))
        if not query_image(handle, 0, image, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        times = [w.FILETIME() for _ in range(4)]
        if not file_times(handle, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        # CIM CreationDate 保留微秒，FILETIME 保留 100 ns。
        if Path(image.value).resolve() != target.executable or created // 10 != target.created // 10:
            raise RuntimeError('上游进程路径或创建时间已变化')
        owner = w.DWORD()
        window_class = ctypes.create_unicode_buffer(256)
        if (not class_name(target.window, window_class, len(window_class))
                or window_class.value in ('ConsoleWindowClass', '#32770') or wait(handle, 0) != 258
                or not win_pid(target.window, ctypes.byref(owner)) or owner.value != target.pid):
            raise RuntimeError('主窗口已消失或归属无法核实')
        if minimized(target.window):
            if not show(target.window, 9):  # SW_RESTORE
                raise RuntimeError('Windows 未能还原目标窗口')
        elif restore_hidden:
            visible = bind(user, 'IsWindowVisible', w.BOOL, w.HWND)
            if not visible(target.window) and not show(target.window, 5):  # SW_SHOW
                raise RuntimeError('Windows 未能显示目标窗口')
        if foreground() != target.window and not set_foreground(target.window):
            raise RuntimeError('Windows 未允许切到前台，请在任务栏选择目标窗口')
    finally:
        close_handle(handle)


def launch(game, executable):
    """使用上游 GUI 自身入口和 Windows 标准权限提示，参数始终为空。"""
    try:
        verb = 'runas' if game in ('starrail', 'zzz') else 'open'
        os.startfile(str(executable), verb, '', str(executable.parent))
    except OSError as exc:
        if getattr(exc, 'winerror', None) == 1223:
            raise RuntimeError('已取消 Windows 权限确认') from exc
        raise RuntimeError(f'Windows 无法启动 {executable.name}：{exc}') from exc
