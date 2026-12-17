"""User-configured Windows game entry points; no automation or task history."""
import json
import subprocess
from pathlib import Path
from . import open_timing, pc_game, upstream_gui

GAMES = {'arknights': '明日方舟', 'endfield': '明日方舟：终末地'}


def load(path, game=None):
    keys = (game,) if game else GAMES
    if not path.exists():
        return dict.fromkeys(keys, '')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or any(not isinstance(data.get(k, ''), str) for k in keys):
        raise ValueError('本地启动路径设置无效，请重新保存')
    return {k: data.get(k, '') for k in keys}


EXES = {'arknights': 'Arknights.exe', 'endfield': 'Launcher.exe'}


def executable(value, game):
    path = Path(value)
    if not value or not path.is_absolute() or path.suffix.lower() != '.exe':
        if game == 'endfield':
            raise ValueError('请在 launch_only.json 中设置鹰角启动器 Launcher.exe 的绝对路径')
        raise ValueError('请设置游戏 Windows EXE 的绝对路径；不支持把模拟器程序当作游戏入口')
    if path.name.casefold() != EXES[game].casefold():
        if game == 'endfield':
            raise ValueError('终末地请配置鹰角启动器 Launcher.exe')
        raise ValueError(f'请选择游戏 {EXES[game]}，不要选择官方启动器或辅助程序')
    if not path.is_file():
        if game == 'endfield':
            raise ValueError('找不到鹰角启动器，请检查 launch_only.json 中保存的终末地路径')
        raise ValueError('找不到游戏 EXE，请检查 launch_only.json 中保存的游戏路径')
    resolved = path.resolve()
    if game == 'endfield' and resolved.name.casefold() != EXES[game].casefold():
        raise ValueError('终末地路径未指向鹰角启动器 Launcher.exe')
    return resolved


def save(path, game, value):
    if game not in GAMES:
        raise ValueError('未知游戏')
    value = str(executable(value, game))
    data = load(path)
    data[game] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)
    return data


def prepare(value, game, maaend_exe='', *, protected, progress, protected_window=None):
    if game == 'endfield':
        from .maaend import check_idle, game_location

        progress('正在核对终末地游戏窗口')
        if protected_window and (bound := protected_window()):
            return bound, '已切换到原会话的终末地窗口'
        path, client = game_location(maaend_exe, value)

        def verified_window():
            if protected_window and (bound := protected_window()):
                return bound
            return pc_game._game_window(client, upstream_gui._processes(names=(client.name,)))

        if window := verified_window():
            return window, '已切换到正在运行的终末地'
        if protected():
            raise RuntimeError('检测到上游执行占用或会话保护，只能切换已核实的游戏窗口')
        upstream = upstream_gui._executable('endfield', maaend_exe)
        helper = upstream.parent / 'agent' / 'go-service.exe'
        if not helper.is_file() or helper.resolve() != helper:
            raise ValueError(f'无法核实 MaaEnd 启动组件：{helper}')
        check_idle(upstream)
        options = {'LaunchGamePCRegion': 'CN', 'LaunchGamePCLauncherPath': 'Manual',
                   'LaunchGamePCLauncherExe': {'LauncherExe': str(path)},
                   'LaunchGamePCGameSetting': 'Yes',
                   'LaunchGamePCDisplayType': 'Fullscreen',
                   'LaunchGamePCResolution': '2560x1600'}
        if window := verified_window():
            return window, '已切换到正在运行的终末地'
        if protected():
            raise RuntimeError('启动前发现会话保护，已取消打开请求')
        if game_location(maaend_exe, value) != (path, client):
            raise RuntimeError('鹰角启动器路径已变化，请核对后重新打开')
        open_timing.mark('preflight_completed')
        progress('正在通过 MaaEnd 打开终末地，等待启动或游戏更新…')
        open_timing.mark('launch_requested')
        result = subprocess.run([str(helper), '--pretask', 'LaunchGamePC',
                                 json.dumps(options, ensure_ascii=False)], cwd=upstream.parent,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding='utf-8', errors='replace', creationflags=subprocess.CREATE_NO_WINDOW)
        open_timing.mark('launch_returned')
        if result.returncode:
            raise RuntimeError(f'MaaEnd 启动游戏失败（退出码 {result.returncode}）：{result.stdout.strip()[-600:]}')
        progress('正在核验终末地游戏窗口')
        window = verified_window()
        if not window:
            raise RuntimeError('MaaEnd 启动步骤已结束，但未找到可信的终末地游戏窗口')
        return window, '终末地游戏已打开'
    path = executable(value, game)
    return pc_game.prepare(path, GAMES[game], workers=(), occupied=lambda rows: protected(),
                           recheck_config=lambda: executable(value, game), progress=progress, timeout=45,
                           support_hint='请检查所配置的游戏入口；更新和登录请通过游戏官方工具处理。')
