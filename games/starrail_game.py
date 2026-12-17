"""Open the locally installed Star Rail client without invoking a daily task."""
import json
from pathlib import Path
import re
from . import pc_game, starrail


EXE = 'StarRail.exe'
WORKERS = ('m7a.exe', 'March7th Assistant.exe', 'March7th Updater.exe')


def _read_config(cli):
    # The shipped configuration stores these values as top-level scalars.
    # Decline unsupported syntax instead of guessing a path or launch mode.
    text = starrail.config_path(cli).read_text(encoding='utf-8-sig')
    values = {}
    for key, default in [('game_path', ''), ('cloud_game_enable', 'false'),
                         ('game_launch_method', 'direct'), ('update_via_launcher', 'false')]:
        rows = re.findall(rf'^{key}[ \t]*:[ \t]*([^\r\n]*)', text, re.M)
        if not rows:
            values[key] = default
            continue
        if len(rows) != 1:
            raise ValueError(f'三月七配置中的 {key} 重复')
        scalar = re.fullmatch(r'''("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^"'#]*)(?:[ \t]+#.*)?''', rows[0].strip())
        if scalar is None:
            raise ValueError(f'无法读取三月七配置中的 {key}')
        value = scalar[1].strip()
        try:
            if value.startswith('"'):
                value = json.loads(value)
            elif value.startswith("'"):
                value = value[1:-1].replace("''", "'")
        except ValueError as exc:
            raise ValueError(f'无法读取三月七配置中的 {key}') from exc
        values[key] = value
    return values


def _installation(cli):
    if not Path(cli).is_absolute():
        raise ValueError('请在崩铁详情填写三月七 m7a.exe 的绝对路径')
    cli = starrail.validate_cli(cli)
    values = _read_config(cli)
    for key in ('cloud_game_enable', 'update_via_launcher'):
        if values[key].casefold() not in ('true', 'false'):
            raise ValueError(f'三月七配置中的 {key} 格式无效')
    if values['cloud_game_enable'].casefold() == 'true':
        raise ValueError('三月七配置使用云崩铁，请先核对本地客户端配置')
    path = Path(values['game_path'])
    if not path.is_absolute() or path.name.casefold() != EXE.casefold():
        raise ValueError(f'三月七配置的 game_path 必须指向本地 StarRail.exe。{pc_game.HOYOPLAY}')
    path = path.resolve()
    if path.name.casefold() != EXE.casefold() or not path.is_file():
        raise FileNotFoundError(f'找不到配置指向的 StarRail.exe（{path}）。{pc_game.HOYOPLAY}')
    return cli, path, values


def prepare(cli, *, protected, progress, timeout=45):
    """Reuse a matching window or launch once and verify the resulting window."""
    cli, path, values = _installation(cli)

    def occupied(rows):
        return (protected() or any(p.exists() for p in starrail.active_markers(cli.parent))
                or any(row['name'].casefold() != EXE.casefold() for row in rows))

    def recheck_config():
        if values['game_launch_method'] != 'direct' or values['update_via_launcher'].casefold() == 'true':
            raise RuntimeError('三月七配置要求专用启动或由启动器更新，请通过所配置的启动器打开游戏')
        if _installation(cli)[1:] != (path, values):
            raise RuntimeError('三月七游戏配置已变化，请重新点击打开')

    return pc_game.prepare(path, '崩铁', workers=WORKERS, occupied=occupied,
                           recheck_config=recheck_config, progress=progress, timeout=timeout)
