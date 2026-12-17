"""ZZZ CLI 的只读配置、存储和占用检查；不启动服务或提供网络控制。"""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys

STORE = Path(__file__).resolve().parents[1] / '.local/zzz_http'


DEFAULT_ROOT = os.getenv('GAMEBOX_ZZZ_ROOT', '')


DEFAULT_PYTHON = os.getenv('GAMEBOX_ZZZ_PYTHON')


INSPECT = '''import ast,hashlib,json,pathlib,sys,yaml
r=pathlib.Path(sys.argv[1])
paths=[r/'config/one_dragon.yml',r/'config/01/one_dragon/_group.yml']
config_bytes,group_bytes=[p.read_bytes() for p in paths]
config=yaml.safe_load(config_bytes)
group=yaml.safe_load(group_bytes)
apps=group['app_list']
group_known=(all(isinstance(a.get('app_id'),str) and a['app_id'] and type(a.get('enabled',False)) is bool for a in apps)
             and len({a['app_id'] for a in apps})==len(apps))
try:
    account=yaml.safe_load((r/'config/01/game_account.yml').read_bytes())
    game_path=account.get('game_path') if isinstance(account,dict) else None
except (OSError,yaml.YAMLError):
    game_path=None
tree=ast.parse((r/'src/one_dragon/base/operation/application/application_const.py').read_text(encoding='utf-8'))
name=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(getattr(t,'id',None)=='ONE_DRAGON_APP_NAME' for t in n.targets))
instances=[{k:i.get(k) for k in ('idx','active','active_in_od')} for i in config['instance_list']]
print(json.dumps(dict(python=sys.version.split()[0],instances=instances,instance_run=config.get('instance_run','全部实例'),
    after_done=config.get('after_done','无'),app=name,enabled=[a['app_id'] for a in apps if a.get('enabled') is True],
    fingerprint=hashlib.sha256(config_bytes+group_bytes).hexdigest(),group_known=group_known,
    game_path=game_path if isinstance(game_path,str) else None,app_ids=[a['app_id'] for a in apps] if group_known else None),ensure_ascii=False))
'''


SYSTEM = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$items=@(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe' OR Name LIKE '%OneDragon%'__PARENT_FILTER__" | ForEach-Object {
    @{pid=[int]$_.ProcessId;name=$_.Name;path=$_.ExecutablePath;command=$_.CommandLine;
      parent=[int]$_.ParentProcessId;
      created=if ($_.CreationDate) {$_.CreationDate.ToUniversalTime().Ticks.ToString()} else {$null}}
})
# 全量监听查询成功后再筛端口；不能把查询失败当成端口空闲。
$ports=@(Get-NetTCPConnection -State Listen | Where-Object {$_.LocalPort -eq 23001} | ForEach-Object {
    @{address=$_.LocalAddress;pid=[int]$_.OwningProcess}
})
@{processes=$items;listeners=$ports} | ConvertTo-Json -Depth 4 -Compress
'''


class AdapterError(RuntimeError):
    pass


def _now():
    return datetime.now().astimezone().isoformat()


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def _exclusive(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as file:
        json.dump(value, file, ensure_ascii=False)


def _read(path):
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise AdapterError('本地保护记录格式无效')
    return value


def system_snapshot(*, parent_pid=None):
    parent_filter = '' if parent_pid is None else f' OR ParentProcessId={int(parent_pid)}'
    script = SYSTEM.replace('__PARENT_FILTER__', parent_filter)
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
        capture_output=True, timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise AdapterError('无法查询进程/端口身份，拒绝连接')
    data = json.loads(result.stdout.decode('utf-8-sig'))
    if not isinstance(data, dict) or any(not isinstance(data.get(k), list) for k in ('processes', 'listeners')):
        raise AdapterError('进程/端口查询结果无效')
    return data


def _inspect_yaml(root, script, failure, *args):
    root = Path(root).resolve()
    # -I 排除上游工作目录、用户包及 PYTHONPATH，解析只加载盒子环境中的依赖。
    result = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', script, str(root), *args],
        cwd=root, capture_output=True, timeout=20,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        if b"No module named 'yaml'" in (result.stderr or b''):
            raise AdapterError('盒子 auto-game-two 环境缺少 PyYAML，请按 environment.yml 修复依赖')
        raise AdapterError(failure)
    return json.loads(result.stdout.decode('utf-8-sig'))


def read_game_path(root):
    """Read only instance 1's game path, independently of the current daily group."""
    script = """import json,pathlib,sys,yaml
account = yaml.safe_load((pathlib.Path(sys.argv[1]) / 'config/01/game_account.yml').read_bytes())
print(json.dumps(account.get('game_path') if isinstance(account, dict) else None))
"""
    return _inspect_yaml(root, script, '无法读取一条龙实例 1 的游戏路径，请检查账户配置')


def read_profile(root):
    profile = _inspect_yaml(root, INSPECT, '无法只读核对上游实例/默认组，请检查安装与配置')
    if not isinstance(profile, dict):
        raise AdapterError('上游配置读取结果无效')
    instances = profile.get('instances', [])
    if (not isinstance(instances, list) or not instances
            or any(not isinstance(i, dict) or type(i.get('idx')) is not int or i['idx'] < 1
                   or any(type(i.get(k)) is not bool for k in ('active', 'active_in_od')) for i in instances)
            or len({i['idx'] for i in instances}) != len(instances)):
        raise AdapterError('上游实例字段不明确，拒绝推测执行范围')
    if [i.get('idx') for i in instances if i.get('active') is True] != [1]:
        raise AdapterError('上游当前账号实例必须为1；本项目不修改账号配置')
    return profile


def upstream_commit(root):
    version = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True,
                             timeout=10, env=dict(os.environ, GIT_OPTIONAL_LOCKS='0'),
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    commit = version.stdout.decode().strip()
    if version.returncode or len(commit) != 40 or any(c not in '0123456789abcdef' for c in commit):
        raise AdapterError('无法记录实际上游 Git commit')
    return commit


def cli_lock(legacy_store):
    # 保持既有兄弟目录，不迁移任何运行记录。
    return Path(legacy_store).with_name('zzz_cli') / 'active.json'


def history(store=STORE):
    return [_read(p) for p in sorted((Path(store) / 'requests').glob('*.json'),
                                    key=lambda p: p.stat().st_mtime, reverse=True)]


class Installation:
    """仅保存配置来源及旧保护目录，不持有服务进程或控制通道。"""
    def __init__(self, root=DEFAULT_ROOT, python=None, store=STORE):
        self.root, self.legacy_python, self.store = Path(root).resolve(), python, Path(store)

    def worker_image(self):
        """外部执行占用的映像线索。已有绑定即使文件已移走也参与核对。"""
        hint = self.legacy_python
        if hint is None:
            config = self.root / 'config/env.yml'
            saved = None
            if config.exists():
                script = """import json,pathlib,sys,yaml
env = yaml.safe_load((pathlib.Path(sys.argv[1])/'config/env.yml').read_bytes())
print(json.dumps(env.get('python_path')))
"""
                saved = _inspect_yaml(self.root, script, '无法核对一条龙 config/env.yml，请修复上游环境配置')
            if saved in (None, '') and DEFAULT_ROOT and DEFAULT_PYTHON and self.root == Path(DEFAULT_ROOT).resolve():
                hint = DEFAULT_PYTHON  # 本项目原安装的历史绑定。
            elif isinstance(saved, str) and Path(saved).is_absolute() and Path(saved).is_file():
                hint = saved
            else:
                raise AdapterError('无法核实该安装的外部解释器，请核对上游 python_path 或恢复原专用解释器路径')
        image = Path(hint)
        if not image.is_absolute() or image.name.casefold() != 'python.exe':
            raise AdapterError('外部执行器身份线索无效，请核对原专用 python.exe 的绝对路径')
        image = image.resolve()
        if image.parent == Path(sys.executable).resolve().parent:
            raise AdapterError('外部解释器绑定指向盒子环境，无法凭映像区分执行器，请核对原专用解释器绑定')
        return image


def legacy_service_guard(store):
    return (Path(store) / 'service.lock').exists()


def legacy_request_guard(store):
    if (Path(store) / 'active.json').exists():
        return True
    # 缺少显式释放字段的旧请求也继续保护；读取失败由调用方保守处理。
    return any(record.get('protected') is not False for record in history(store))


def other_workers(rows, installation, pid=None, extra_image=None):
    images = {installation.worker_image()}
    if extra_image is not None:
        images.add(extra_image)
    if DEFAULT_ROOT and DEFAULT_PYTHON and installation.root == Path(DEFAULT_ROOT).resolve():
        images.add(Path(DEFAULT_PYTHON).resolve())
    # EnvConfig.pythonw_path / write_env_bat 使用已绑定解释器同目录的 pythonw.exe。
    images.update([image.with_name('pythonw.exe') for image in images])
    workers = []
    for row in rows:
        if pid is not None and row.get('pid') == pid:
            continue
        name = row.get('name', '').casefold()
        path = Path(row.get('path') or '')
        image = path.resolve() if path.is_absolute() else None
        command = (row.get('command') or '').casefold()
        if ('onedragon' in name or image is None or not command or image in images
                or (name in ('python.exe', 'pythonw.exe') and image.is_relative_to(installation.root))
                or 'zzz_od' in command or 'zzz_worker.py' in command):
            workers.append(row)
    return workers


def inspect_occupancy(installation):
    service = legacy_service_guard(installation.store)
    request = legacy_request_guard(installation.store)
    snapshot = system_snapshot()
    workers = other_workers(snapshot['processes'], installation)
    details = [f'{p.get("name", "进程")} PID {p.get("pid", "未知")}' for p in workers]
    details += [f'23001 监听 PID {p.get("pid", "未知")}' for p in snapshot['listeners']]
    notes = ['旧服务保护仍在，请人工核对'] if service else []
    if request:
        notes.append('旧请求未明确释放，保留保护')
    if details:
        notes.append('仍有执行占用或进程身份未核验：' + '、'.join(details))
    return dict(service_guard=service, request_guard=request,
                occupied=bool(workers or snapshot['listeners']),
                message='；'.join(notes) or '未发现已知一条龙执行占用')
