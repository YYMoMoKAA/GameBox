"""只保存新项目自身的设置，不写上游配置。"""
import json
import os
from pathlib import Path

SETTINGS = Path(__file__).resolve().parent / '.local/settings.json'
DEFAULT_CLI = os.getenv('GAMEBOX_M7A', '')
M9A_SETTINGS = SETTINGS.with_name('m9a_settings.json')
DEFAULT_M9A = {'executable': os.getenv('GAMEBOX_M9A', ''), 'instance': 'default'}
ZZZ_SETTINGS = SETTINGS.with_name('zzz_settings.json')
DEFAULT_ZZZ = {'root': os.getenv('GAMEBOX_ZZZ_ROOT', ''),
               'python': os.getenv('GAMEBOX_ZZZ_PYTHON'),
               'close_game': True}


def _write_settings(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def load_zzz_settings(path=ZZZ_SETTINGS):
    if not path.exists():
        return dict(DEFAULT_ZZZ)
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('root'), str) or not data['root']:
        raise ValueError('绝区零上游目录配置无效')
    if 'python' in data and (not isinstance(data['python'], str) or not data['python'].strip()):
        raise ValueError('绝区零旧执行器路径无效，请核对原配置')
    return {'root': data['root'], 'python': data.get('python'), 'close_game': True}


def save_zzz_settings(root, python=None, path=ZZZ_SETTINGS, *, close_game=True):
    if not root or (python is not None and not str(python).strip()):
        raise ValueError('绝区零位置配置不能为空')
    if type(close_game) is not bool:
        raise ValueError('绝区零自动关闭游戏偏好必须为布尔值')
    if path.with_name('zzz_cli').joinpath('active.json').exists():
        raise ValueError('绝区零仍有受保护的 CLI 会话，请保留原位置设置直至会话结束或完成复核')
    if python is None and path.exists():
        previous = load_zzz_settings(path)
        if previous['python'] and Path(root).resolve() != Path(previous['root']).resolve():
            raise ValueError('原安装有执行器绑定，请先核对新安装与旧会话再迁移')
        python = previous['python']
    data = {'root': str(root), 'close_game': close_game}
    if python is not None:
        data['python'] = str(python)
    _write_settings(path, data)


def load_settings(path=SETTINGS, *, occupancy_only=False):
    if not path.exists():
        return {'cli': DEFAULT_CLI, 'task': 'routine', 'close_game': True}
    data = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(data, dict) or not isinstance(data.get('cli'), str) or not data['cli'].strip()
            or (not occupancy_only and data.get('task') not in ('routine', 'daily'))):
        raise ValueError('本地配置无效；请核对已保存的三月七路径')
    # Runtime defaults leave the persisted path and legacy settings untouched.
    return {**data, 'task': 'routine', 'close_game': True}


def save_settings(cli, task='routine', path=SETTINGS, *, close_game=True):
    if task != 'routine':
        raise ValueError('当前只支持 routine（日常）')
    if type(close_game) is not bool:
        raise ValueError('自动关闭游戏偏好必须为布尔值')
    _write_settings(path, {'cli': str(cli), 'task': task, 'close_game': close_game})


def load_m9a_settings(path=M9A_SETTINGS, *, occupancy_only=False):
    if not path.exists():
        return dict(DEFAULT_M9A, close_mumu=True, quit_m9a=True)
    data = json.loads(path.read_text(encoding='utf-8'))
    fields = ('executable',) if occupancy_only else DEFAULT_M9A
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) or not data[k].strip() for k in fields):
        raise ValueError('M9A 本地路径或实例配置无效')
    # Both the single-game and queue entry points use the default cleanup policy.
    return {**{k: data[k] for k in fields}, 'close_mumu': True, 'quit_m9a': True}


def save_m9a_settings(executable, instance, path=M9A_SETTINGS, *, close_mumu=True, quit_m9a=True):
    if not executable or not instance:
        raise ValueError('M9A 路径和实例 ID 不能为空')
    if type(close_mumu) is not bool or type(quit_m9a) is not bool:
        raise ValueError('关闭 MuMu 偏好格式无效')
    _write_settings(path, dict(executable=str(executable), instance=instance, close_mumu=close_mumu, quit_m9a=quit_m9a))
