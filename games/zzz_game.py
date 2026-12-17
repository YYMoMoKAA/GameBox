"""Open the installed Zenless Zone Zero client using instance 1's saved path."""
from pathlib import Path

from . import pc_game, zzz_support as zzz, zzz_cli


WORKERS = (zzz_cli.EXE, 'OneDragon-Launcher.exe', 'python.exe', 'pythonw.exe')


def _installation(root):
    if not Path(root).is_absolute():
        raise ValueError('请填写一条龙安装目录的绝对路径')
    root = Path(root).resolve()
    if not (root / zzz_cli.EXE).is_file():
        raise FileNotFoundError('一条龙目录中找不到 OneDragon-RuntimeLauncher.exe，请检查详情页配置')
    saved = zzz.read_game_path(root)
    path = Path(saved) if isinstance(saved, str) else Path()
    expected = zzz_cli.GAME_EXE
    if not path.is_absolute() or path.name.casefold() != expected.casefold():
        raise ValueError(f'请在一条龙实例 1 的账户管理中配置本地 {expected}。{pc_game.HOYOPLAY}')
    path = path.resolve()
    if path.name.casefold() != expected.casefold() or not path.is_file():
        raise FileNotFoundError(f'找不到一条龙实例 1 的 {expected}（{path}）。{pc_game.HOYOPLAY}')
    return path


def prepare(root, python, *, protected, progress, timeout=45):
    path = _installation(root)
    installation = zzz.Installation(root, python)

    def occupied(rows):
        if protected():
            return True
        return bool(zzz.other_workers(rows, installation))

    def recheck_config():
        if _installation(root) != path:
            raise RuntimeError('一条龙实例 1 的游戏路径已变化，请重新点击打开')

    return pc_game.prepare(path, '绝区零', workers=WORKERS, occupied=occupied,
                           recheck_config=recheck_config, progress=progress, timeout=timeout)
