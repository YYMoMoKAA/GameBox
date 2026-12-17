"""Open the game on the saved MuMu target, independently of M9A daily runs."""
from pathlib import Path
import re
import socket
import subprocess
import time

from . import m9a, mumu, open_timing, upstream_gui


PACKAGE = 'com.shenlan.m.reverse1999'
ACTIVITY = r'ActivityRecord\{[a-fA-F0-9]+ u(\d+) ([\w.]+)/[\w.$]+ t(\d+)\}'
DUMP = 'dumpsys activity activities'
ADB_SERVER = ('127.0.0.1', 5037)
# A port without an explicit hostname is local for adb server auto-start.
ADB_PREFIX = ('-L', f'tcp:{ADB_SERVER[1]}')


class ForegroundUnavailable(RuntimeError):
    pass


def _activities(output):
    """Only accept a recognizable resumed activity and attached task records."""
    for marker in (r'topResumedActivity=', r'Resumed:\s*', r'mResumedActivity:\s*'):
        resumed = set(re.findall(r'^\s*' + marker + ACTIVITY, output, re.M))
        if resumed:
            break
    if len(resumed) != 1:
        raise ForegroundUnavailable('无法核实 Android 当前前台应用')
    user, package, task = resumed.pop()
    if user != '0':
        raise RuntimeError('MuMu 当前前台应用不属于 Android 用户 0')
    if package == PACKAGE:
        return int(task), True
    history = re.findall(r'^\s*(?:\* )?Hist #\d+:\s*(.+)$', output, re.M)
    if not history or not any(re.match(ACTIVITY, entry.strip()) for entry in history):
        raise ForegroundUnavailable('无法核实 Android 任务列表')
    tasks = set()
    for entry in history:
        match = re.fullmatch(ACTIVITY, entry.strip())
        if not match and f' {PACKAGE}/' in entry:
            raise RuntimeError('找到 1999 活动，但任务身份或状态无法核实')
        if match and match[1] == '0' and match[2] == PACKAGE:
            tasks.add(int(match[3]))
    if len(tasks) > 1:
        raise RuntimeError('找到多个游戏任务，无法确认应切换到哪一个')
    return next(iter(tasks), None), False


def _adb_request(client, stream, command):
    payload = command.encode('ascii')
    client.sendall(f'{len(payload):04x}'.encode('ascii') + payload)
    if stream.read(4) != b'OKAY':
        raise RuntimeError(f'现有 ADB 服务未接受 {command}')


def _existing_adb_dump(serial):
    """Read from the existing ADB server without starting it or connecting a device."""
    try:
        with socket.create_connection(ADB_SERVER, timeout=5) as client, client.makefile('rb') as stream:
            for command in (f'host:transport:{serial}', f'shell:{DUMP}'):
                _adb_request(client, stream, command)
            limit = 4 * 1024 * 1024
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise RuntimeError('Android 任务清单超出可核实范围')
            return data.decode('utf-8', errors='replace')
    except OSError as exc:
        raise RuntimeError('执行保护期间无法查询现有 ADB；请从任务栏切换 MuMu 窗口') from exc


def _adb(adb, *args):
    return subprocess.run([str(adb), *args], cwd=adb.parent,
                          capture_output=True, timeout=8,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _output(reply, error):
    if reply.returncode:
        raise RuntimeError(f'{error}（ADB 退出码 {reply.returncode}）')
    return reply.stdout.decode('utf-8', errors='replace').strip()


def _check_adb_server(version):
    """An incompatible adb client may kill the shared server automatically."""
    try:
        client = socket.create_connection(ADB_SERVER, timeout=3)
    except ConnectionRefusedError:
        return  # The target adb may start a server when no server is listening.
    with client, client.makefile('rb') as stream:
        _adb_request(client, stream, 'host:version')
        if stream.read(4) != b'0004':
            raise RuntimeError('无法核实本机 ADB 服务版本')
        current = stream.read(4)
        if not re.fullmatch(rb'[0-9a-fA-F]{4}', current) or int(current, 16) != version:
            raise RuntimeError('现有 ADB 服务与 MuMu ADB 版本不匹配，已取消操作以保留现有连接')


def _window(target, info):
    pid, hwnd = info.get('pid'), info.get('main_wnd')
    if (type(pid) is not int or pid <= 0 or not isinstance(hwnd, str)
            or not re.fullmatch(r'(?:0[xX])?[\da-fA-F]+', hwnd) or not int(hwnd, 16)):
        raise RuntimeError('MuMu 未报告可核实的主窗口或其进程 PID')
    rows = upstream_gui._processes(pid)
    image = target.manager.with_name('MuMuPlayer.exe')
    if (len(rows) != 1 or rows[0]['pid'] != pid or not rows[0].get('path')
            or Path(rows[0]['path']).resolve() != image
            or type(rows[0].get('created')) is not int or rows[0]['created'] <= 0):
        raise RuntimeError('MuMu 主窗口进程路径、PID 或创建时间无法核实')
    return upstream_gui.Inspection(image, int(hwnd, 16), pid, rows[0]['created'])


def prepare(executable, instance, *, protected, progress, app_timeout=45):
    """Prepare or reuse the game and return one verified host window for GUI activation."""
    if not Path(executable).is_absolute():
        raise ValueError('请先填写有效的 M9A 安装绝对路径')
    adb, serial = m9a.saved_adb(executable, instance)
    adb = adb.resolve()
    if adb.name.casefold() != 'adb.exe':
        raise ValueError('保存的设备未使用 MuMu 安装目录中的 adb.exe')
    manager = adb.with_name('MuMuManager.exe')
    target, info = mumu.inspect_target(manager, serial, for_startup=True)
    if target.manager != manager:
        raise ValueError('MuMuManager.exe 与已保存 ADB 不在同一安装目录')
    if target.index != '0':
        raise ValueError(f'保存的 ADB 目标对应 MuMu 实例 {target.index}，这里只操作实例 0')

    m9a_exe = Path(executable).resolve()

    def occupied():
        if protected():
            return True
        for row in upstream_gui._processes():
            image = Path(row['path']).resolve() if row.get('path') else None
            if upstream_gui._related('1999', m9a_exe, row, image):
                return True
        return False

    def require_idle():
        if occupied():
            raise RuntimeError('检测到日常执行、会话保护或 M9A/Agent 占用，已停止启动或切换 Android 任务')

    def runtime(expected=None):
        current, live = mumu.inspect_target(manager, serial)
        if (current.index != target.index or live['created_timestamp'] != info['created_timestamp']
                or (expected is not None and current != expected)):
            raise RuntimeError('MuMu 实例运行身份已变化')
        if not live['is_process_started'] or not live['is_android_started']:
            raise RuntimeError('目标 MuMu Android 尚未就绪')
        mumu._verify_adb_endpoint(live, serial)
        return current, live

    def shell(*args):
        if protected():
            raise RuntimeError('已出现日常或会话保护，停止当前 ADB 操作')
        _check_adb_server(client_version)
        return _adb(adb, *ADB_PREFIX, '-s', serial, 'shell', *args)

    if occupied():
        if not info['is_process_started'] or not info['is_android_started']:
            raise RuntimeError('日常或会话受保护，目标 MuMu 尚未就绪')
        boot, _ = runtime()
        progress('受执行保护，仅核对游戏是否已在前台')
        _, foreground = _activities(_existing_adb_dump(serial))
        if not foreground:
            raise RuntimeError('日常或会话受保护，只能切换已经显示游戏的 MuMu 窗口')
        return _window(boot, runtime(boot)[1]), '已切换到正在运行的游戏'

    version = re.search(r'^Android Debug Bridge version 1\.0\.(\d+)\r?$',
                        _output(_adb(adb, 'version'), '无法核实 MuMu ADB 版本'), re.M)
    if version is None:
        raise RuntimeError('无法核实 MuMu ADB 客户端版本')
    client_version = int(version[1])

    def before_change():
        require_idle()
        _check_adb_server(client_version)

    mumu.ensure_ready(target, adb, progress=progress, before_change=before_change, adb_prefix=ADB_PREFIX)
    boot, _ = runtime()
    progress('正在核对 1999 安装及 Android 任务')
    if _output(shell('am', 'get-current-user'), '无法查询 Android 用户') != '0':
        raise RuntimeError('当前不是 Android 用户 0，无法安全启动此游戏')

    def activity():
        return _activities(_output(shell(*DUMP.split()), '无法查询 Android 任务'))

    task, foreground = activity()
    if foreground:
        return _window(boot, runtime(boot)[1]), '已切换到正在运行的游戏'

    paths = _output(shell('pm', 'path', '--user', '0', PACKAGE), '未确认 1999 已安装')
    if not any(line.startswith('package:/') for line in paths.splitlines()):
        raise RuntimeError('指定 MuMu 实例未找到 1999 安装包')
    components = _output(shell('cmd', 'package', 'resolve-activity', '--brief', '--user', '0',
                               '-a', 'android.intent.action.MAIN', '-c', 'android.intent.category.LAUNCHER',
                               PACKAGE), '无法解析 1999 Launcher Activity')
    if not re.fullmatch(re.escape(PACKAGE) + r'/[\w.$]+', components.split('\n')[-1].strip()):
        raise RuntimeError('未找到可核实的 1999 Launcher Activity')

    require_idle()
    runtime(boot)
    task, foreground = activity()
    if foreground:
        return _window(boot, runtime(boot)[1]), '已切换到正在运行的游戏'
    if task is None:
        process = shell('pidof', PACKAGE)
        if process.returncode != 1 or process.stdout.strip() or process.stderr.strip():
            raise RuntimeError('游戏进程已存在或无法核实 Android 进程状态，未重复启动')

    if protected():
        raise RuntimeError('已出现日常或会话保护，取消打开请求')
    open_timing.mark('preflight_completed')
    if task is not None:
        progress('正在恢复已有的 1999 Android 任务')
        open_timing.mark('task_restore_requested')
        _output(shell('am', 'task', 'focus', str(task)), 'Android 拒绝恢复原游戏任务')
    else:
        progress('正在进入重返未来：1999')
        try:
            open_timing.mark('launch_requested')
            reply = mumu._run(manager, ['control', '-v', target.index, 'app', 'launch', '--package', PACKAGE])
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError('MuMu 游戏启动命令超时；请检查实例窗口，未重复发送') from exc
        mumu._check_control_reply(reply, 'MuMu 游戏启动命令')

    open_timing.mark('launch_returned' if task is None else 'task_restore_returned')
    deadline = time.monotonic() + app_timeout
    while True:
        runtime(boot)
        try:
            current_task, foreground = activity()
        except ForegroundUnavailable:
            foreground = False  # Android 可在切换 Activity 时短暂没有前台。
        if foreground:
            if task is not None and current_task != task:
                raise RuntimeError('前台游戏任务与原 Android 任务身份不同')
            return _window(boot, runtime(boot)[1]), '已恢复原游戏任务' if task is not None else '游戏已打开'
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('已提交一次打开请求，等待 1999 进入 Android 前台超时')
        time.sleep(min(1, remaining))
