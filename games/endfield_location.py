"""Resolve the CN launcher without starting MaaEnd or changing its settings."""
from pathlib import Path
import re
import winreg


UNINSTALL = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\33a0a6296a20400d503c59ac0fd6341e'
PROTOCOL = r'hypergryphlauncher-abYeZZ16BPluCFyT\shell\open\command'


def _value(root, key, name, view=0):
    try:
        with winreg.OpenKey(root, key, 0, winreg.KEY_QUERY_VALUE | view) as handle:
            value, kind = winreg.QueryValueEx(handle, name)
    except FileNotFoundError:
        return ''
    except OSError as exc:
        raise ValueError(f'无法读取国服启动器安装登记，请核对登记权限：{exc}') from exc
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(value, str):
        raise ValueError('鹰角启动器登记值无效，请修复安装登记')
    return value.strip()


def _registered():
    paths = set()
    for root, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
                       (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                       (winreg.HKEY_CURRENT_USER, 0)):
        folder = _value(root, UNINSTALL, 'InstallLocation', view)
        if folder:
            paths.add(Path(folder) / 'Launcher.exe')
    command = _value(winreg.HKEY_CLASSES_ROOT, PROTOCOL, '')
    if command:
        match = re.match(r'^(?:"([^"]+)"|([^\s"]+))(?:\s|$)', command)
        if not match:
            raise ValueError('鹰角启动器协议命令不明确，请修复安装登记')
        paths.add(Path(match[1] or match[2]))
    if not paths:
        raise ValueError('国服启动器登记缺失，请修复安装登记或在 MaaEnd 首项设置 Manual 路径')
    if len(paths) > 1:
        locations = '、'.join(sorted(map(str, paths)))
        raise ValueError(f'国服启动器登记冲突：{locations}。请核对迁移后的安装登记或在 MaaEnd 首项指定 Manual')
    return paths.pop()


def _option(options, key, kind):
    entry = options.get(key)
    if not isinstance(entry, dict) or entry.get('type') != kind:
        raise ValueError(f'MaaEnd 首项缺少有效的 {key}，请在上游核对并保存')
    return entry


def resolve(instance, legacy):
    if not isinstance(legacy, (str, Path)):
        raise ValueError('无法读取旧启动器绑定，请核对 launch_only.json')
    if instance.get('controllerName') != 'Win32-Front':
        raise ValueError('请核对 MaaEnd 首项的 Win32-Front 控制器')
    tasks = instance.get('tasks')
    if not isinstance(tasks, list) or not all(isinstance(t, dict) and isinstance(t.get('taskName'), str) for t in tasks):
        raise ValueError('MaaEnd 首项任务列表无效，请在上游核对并保存')
    pre = [t for t in tasks if t['taskName'] == '__MXU_PRETASK__LaunchGamePC']
    if not pre and legacy:
        # Older profiles can contain only daily tasks, with the launcher bound by the box.
        path = Path(legacy)
    else:
        if len(pre) != 1 or not isinstance(pre[0].get('optionValues'), dict):
            raise ValueError('请在 MaaEnd 首项核对唯一的启动游戏前置配置并保存')
        options = pre[0]['optionValues']
        if _option(options, 'LaunchGamePCRegion', 'select').get('caseName') != 'CN':
            raise ValueError('仅支持 MaaEnd 国服 CN，请核对首项区服')
        mode = _option(options, 'LaunchGamePCLauncherPath', 'select').get('caseName')
        if mode == 'Auto':
            path = _registered()
        elif mode == 'Manual':
            values = _option(options, 'LaunchGamePCLauncherExe', 'input').get('values')
            value = values.get('LauncherExe') if isinstance(values, dict) else None
            if not isinstance(value, str) or not value.strip():
                raise ValueError('请在 MaaEnd 首项明确保存 Manual 启动器路径')
            value = value.strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            path = Path(value)
        else:
            raise ValueError('无法识别启动器模式，请核对 MaaEnd 首项 Auto 或 Manual')
    if legacy and Path(legacy) != path:
        raise ValueError(f'上游位置 {path} 与旧启动器位置 {legacy} 冲突，请核实迁移后核对 launch_only.json')
    if not path.is_absolute() or path.name.casefold() != 'launcher.exe' or not path.is_file() or path.resolve() != path:
        raise ValueError(f'无法核实鹰角 Launcher.exe：{path}，请检查启动器安装位置')
    client = path.parent / 'games/Endfield Game/Endfield.exe'
    if not client.is_file() or client.resolve() != client:
        raise ValueError(f'无法核实终末地客户端：{client}，请核对安装位置')
    return path, client
