"""MFAAvalonia 原实例启动及会话观察；不写入上游配置。

依据官方同版本 README 的启动参数。quit-after-run 和入口退出均不是任务成功证据。
本模块没有上游 run ID/结果/停止协议，只保存本启动器自己的请求记录。
"""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import locale
from pathlib import Path
import re
import subprocess
from threading import Lock
import uuid
from . import mumu
from .file_access import open_shared_read

STORE = Path(__file__).resolve().parents[1] / '.local/m9a'
INSTANCE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]*')
OUTCOME_LABELS = {'succeeded': '上游队列成功', 'failed': '上游队列失败', 'stopped': '上游队列已停止',
                  'rejected': '上游拒绝启动', 'update_handoff': '更新重启，后续执行未关联', 'interrupted': '执行异常中断'}
_record_io = Lock()


def outcome_label(record):
    if record['state'] == 'not_started':
        return '未提交 M9A'
    return OUTCOME_LABELS.get(record.get('upstream_outcome'), '结果未知')


@dataclass(frozen=True)
class Profile:
    executable: Path
    instance: str
    version: str
    tasks: tuple[str, ...]
    fingerprint: str
    connection_note: str
    start_blocker: str
    task_entries: tuple[str, ...] = ()


def _saved_adb(root, info, data):
    controllers = info.get('controller')
    name = data.get('CurrentControllerName')
    if not isinstance(controllers, list) or not isinstance(name, str) or not name:
        raise ValueError('缺少保存的控制器，请在 M9A 中选择并保存 ADB 设备')
    selected = [c for c in controllers if isinstance(c, dict) and c.get('name') == name]
    if len(selected) != 1 or str(selected[0].get('type', '')).lower() != 'adb':
        raise ValueError('当前仅支持已保存 ADB 目标的模拟器配置，请在 M9A 中核对控制器')
    device = data.get('AdbDevice')
    if not isinstance(device, dict):
        raise ValueError('未保存 ADB 连接目标，请在 M9A 中刷新、选择设备并保存')
    serial, adb = device.get('AdbSerial'), device.get('AdbPath')
    if not isinstance(serial, str) or not serial.strip():
        raise ValueError('保存的 ADB 地址为空，请在 M9A 中选择设备并保存')
    if not isinstance(adb, str) or not adb.strip():
        raise ValueError('保存的 ADB 程序路径为空，请在 M9A 中核对并保存')
    adb_path = Path(adb)
    if not adb_path.is_absolute():
        adb_path = root / adb_path
    if not adb_path.is_file():
        raise ValueError('保存的 ADB 程序不存在，请在 M9A 中核对并保存')
    return adb_path, serial


def _connection_preflight(root, info, data):
    """仅预检上游恢复配置；v2.16.4 没有外部连接就绪查询。"""
    _, serial = _saved_adb(root, info, data)
    # 默认值来自 v2.16.4 ConnectSettingsUserControlModel；不是运行状态。
    defaults = dict(RememberAdb=True, UseFingerprintMatching=True,
                    AutoDetectOnConnectionFailed=True, AutoConnectAfterRefresh=True,
                    RetryOnDisconnected=False, AllowAdbRestart=True, AllowAdbHardRestart=True)
    settings = {}
    for key, default in defaults.items():
        settings[key] = data.get(key, default)
        if type(settings[key]) is not bool:
            raise ValueError(f'连接恢复配置 {key} 格式无效，请在 M9A 中核对')
    mode = ('启用指纹匹配，自动恢复仍可能未选中设备' if settings['UseFingerprintMatching']
            else '配置为直接恢复保存设备')
    on_off = lambda key: '开' if settings[key] else '关'
    note = (f'保存目标：{serial}；{mode}；'
            f'记住设备={on_off("RememberAdb")}，失败自动检测={on_off("AutoDetectOnConnectionFailed")}，'
            f'刷新后连接={on_off("AutoConnectAfterRefresh")}；'
            f'模拟器自动启动={on_off("RetryOnDisconnected")}，'
            f'ADB 重启/强制重启={on_off("AllowAdbRestart")}/{on_off("AllowAdbHardRestart")}；'
            'M9A 实际连接及画面未验证')
    # CLI 的 AutoStart 分支跳过普通启动设备恢复，且没有外部 ready 协议。
    # 保留确定的保存目标，并让上游处理 CurrentDevice 为空时的连接恢复。
    blocker = ''
    if not settings['RememberAdb']:
        blocker = ('M9A 未启用 RememberAdb（记住 ADB 设备），不能按保存目标恢复；'
                   '请在上游连接设置中启用并保存，然后重新检查。未提交任务。')
    elif not settings['AutoDetectOnConnectionFailed']:
        blocker = ('M9A 未启用 AutoDetectOnConnectionFailed（连接失败时自动检测），'
                   'CLI 可能因未选择设备而直接拒绝启动；请在上游连接设置中启用并保存，'
                   '然后重新检查。未提交任务。')
    return note, blocker


def _instance_config(executable, instance):
    exe = Path(executable).resolve()
    if exe.name.lower() != 'm9a.exe' or not exe.is_file():
        raise ValueError('请选择安装目录中的 m9a.exe')
    if not isinstance(instance, str) or not INSTANCE_ID.fullmatch(instance):
        raise ValueError('必须使用确切实例 ID，如 default')
    root = exe.parent
    interface = (root / 'interface.json').read_bytes()
    info = json.loads(interface.decode('utf-8-sig'))
    if not isinstance(info, dict) or info.get('name') != 'm9a' or info.get('interface_version') != 2:
        raise ValueError('不是受支持的 M9A PI v2 安装目录')
    path = (root / 'config/instances' / f'{instance}.json').resolve()
    if not path.is_relative_to(root):
        raise ValueError('实例配置路径超出安装目录')
    raw = path.read_bytes()
    data = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('实例配置不是 JSON 对象')
    return exe, interface, raw, info, data


def saved_adb(executable, instance):
    """只读指定实例的设备配置，独立于日常任务和恢复选项。"""
    exe, _, _, info, data = _instance_config(executable, instance)
    return _saved_adb(exe.parent, info, data)


def inspect_profile(executable, instance='default', *, switches=None):
    """只读任务范围；仅接受精确实例 ID，不以名称模糊匹配。"""
    exe, interface, raw, info, data = _instance_config(executable, instance)
    if switches is not None:
        set_task_switches(data, switches)
        # 预览校验针对方案应用后的配置。上游临时改开关不改变预览，
        # 任务参数、设备或顺序变化仍要求重新检查。
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    items, order = data.get('TaskItems'), data.get('CurrentTasks')
    if not isinstance(items, list) or not isinstance(order, list):
        raise ValueError('不支持的 MFAAvalonia 实例配置格式')
    selected = {}
    for task in items:
        if not isinstance(task, dict) or type(task.get('default_check')) is not bool:
            raise ValueError('任务勾选格式无效')
        if task['default_check']:
            name, entry = task.get('name'), task.get('entry')
            if not isinstance(name, str) or not name or not isinstance(entry, str) or not entry:
                raise ValueError('已选任务缺少名称或入口')
            key = f'{name}<|||>{entry}'
            if key in selected:
                raise ValueError('实例存在重复任务，无法确认范围')
            selected[key] = name
    if not selected:
        raise ValueError('实例没有已保存的勾选任务，请在 M9A 中勾选并保存')
    if any(order.count(key) != 1 for key in selected):
        raise ValueError('已选任务顺序缺失或重复，请在 M9A 中核对并保存')
    tasks = tuple(selected[key] for key in order if isinstance(key, str) and key in selected)
    connection_note, start_blocker = _connection_preflight(exe.parent, info, data)
    if not any(key.endswith('<|||>StartUp') for key in selected):
        connection_note += '；注意：未勾选“启动游戏”，请在 M9A 中自行启用并放在日常任务之前'
    return Profile(exe, instance, str(info.get('version', '未知')), tasks,
                   hashlib.sha256(interface + b'\0' + raw).hexdigest(),
                   connection_note, start_blocker, tuple(key.split('<|||>')[1] for key in order if isinstance(key, str) and key in selected))


def task_switch_rows(data):
    items, order = data.get('TaskItems'), data.get('CurrentTasks')
    if not isinstance(items, list) or not isinstance(order, list) or not items:
        raise ValueError('M9A 任务列表或顺序不可核实')
    rows = {}
    for row in items:
        if (not isinstance(row, dict) or type(row.get('default_check')) is not bool
                or any(not isinstance(row.get(k), str) or not row[k] for k in ('name', 'entry'))):
            raise ValueError('M9A 任务标识或开关无效')
        key = f'{row["name"]}<|||>{row["entry"]}'
        if key in rows or order.count(key) != 1:
            raise ValueError('M9A 任务标识重复或不在已保存顺序中')
        rows[key] = row
    return rows


def set_task_switches(data, switches):
    rows = task_switch_rows(data)
    if difference := task_switch_difference(rows, switches):
        raise ValueError(difference)
    for key, row in rows.items():
        row['default_check'] = switches[key]


def task_switch_difference(current, saved):
    added = current.keys() - saved.keys()
    removed = saved.keys() - current.keys()
    if not added and not removed:
        return ''
    lines = ['M9A 任务列表与方案不同。']
    for heading, keys in (('当前列表新增', added), ('仅旧方案包含', removed)):
        if keys:
            lines.append(f'{heading}：' + '、'.join(key.replace('<|||>', ' / ') for key in sorted(keys)))
    lines.append('请在 M9A 中核对并保存所需开关，关闭 M9A 后，对这份方案点击「覆盖当前」，再重新选择应用。')
    return '\n'.join(lines)


def build_start_command(profile, *, quit_m9a=True):
    return [str(profile.executable), '--instance', profile.instance,
            '--autostart'] + (['--quit-after-run'] if quit_m9a else [])


def related_processes(executable):
    """只读 Windows 进程；查询失败必须阻止启动，不假定空闲。

    保守拒绝所有 M9A/MFAA/CLI 进程；Agent 通过本安装目录的 Python 路径识别。
    固定 PowerShell 脚本没有插入用户路径，不执行任何上游文件。
    """
    script = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
              "$ErrorActionPreference='Stop'; $p=@(Get-CimInstance Win32_Process -Filter "
              "\"Name='m9a.exe' OR Name='MFAAvalonia.exe' OR Name='MaaPiCli.exe' "
              "OR Name='python.exe' OR Name='pythonw.exe'\" | "
              "Select-Object Name,ProcessId,ExecutablePath,CommandLine); ConvertTo-Json -InputObject $p -Compress")
    proc = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                          capture_output=True, timeout=30,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if proc.returncode:
        raise RuntimeError('无法只读核实 M9A/Agent 进程，禁止启动')
    rows = json.loads(proc.stdout.decode('utf-8-sig'))
    if not isinstance(rows, list):
        raise ValueError('无法解析 M9A 进程清单')
    python_root = (Path(executable).resolve().parent / 'python').resolve()
    found = []
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get('Name'), str)
                or type(row.get('ProcessId')) is not int or row['ProcessId'] <= 0):
            raise ValueError('进程清单字段缺失，不能确认空闲')
        name = str(row.get('Name', '')).lower()
        if name in ('m9a.exe', 'mfaavalonia.exe', 'maapicli.exe'):
            found.append(row['ProcessId'])
        elif name in ('python.exe', 'pythonw.exe'):
            path = row.get('ExecutablePath')
            if not path:
                raise RuntimeError('Python 进程路径不可读，无法排除 M9A Agent')
            if Path(path).resolve().is_relative_to(python_root):
                found.append(row['ProcessId'])
            else:
                command = row.get('CommandLine')
                if not isinstance(command, str):
                    raise RuntimeError('Python 命令行不可读，无法排除其他安装的 Agent')
                if 'agent/main.py' in command.lower().replace('\\', '/'):
                    found.append(row['ProcessId'])
        else:
            raise ValueError('进程清单包含意外类型，不能确认空闲')
    return found


def _write(path, data):
    temporary = path.with_suffix('.tmp')
    with _record_io:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)


def read_saved_record(path):
    # 今日结果读取可与会话写入并行；Windows 会拒绝替换仍打开的目标。
    with _record_io:
        with open_shared_read(path) as stream:
            return json.load(stream)


def _record_path(store, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f]{32}', request_id):
        raise ValueError('无效启动器请求编号')
    return Path(store) / f'{request_id}.json'


def _validate_record(data):
    if not isinstance(data, dict):
        raise ValueError('启动请求记录不是 JSON 对象')
    _record_path(STORE, data.get('request_id'))
    if (any(not isinstance(data.get(k), str) or not data[k]
            for k in ['executable', 'instance', 'process'])
            or not isinstance(data.get('tasks'), list)
            or not all(isinstance(t, str) for t in data['tasks'])
            or data.get('state') not in ('unknown', 'not_started')
            or 'exit_code' not in data
            or (data['exit_code'] is not None and type(data['exit_code']) is not int)):
        raise ValueError('启动请求记录字段缺失或不受支持')


def active_request(store=STORE):
    path = Path(store) / 'active.json'
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    _validate_record(data)
    return data


def read_history(store=STORE):
    root = Path(store)
    records = []
    for path in sorted(root.glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True):
        if re.fullmatch(r'[0-9a-f]{32}', path.stem):
            data = json.loads(path.read_text(encoding='utf-8'))
            _validate_record(data)
            if data.get('request_id') != path.stem:
                raise ValueError('请求记录编号冲突')
            records.append(dict(replay_result(data, store), entry_output=read_entry_output(store, path.stem)))
            if len(records) == 50:
                break
    return records


def read_entry_output(store, request_id):
    path = _record_path(store, request_id).with_suffix('.log')
    if not path.exists():
        return ''
    with path.open('rb') as stream:
        offset = max(0, path.stat().st_size - 32768)
        stream.seek(offset)
        raw = stream.read()
    if offset and b'\n' in raw:
        raw = raw.split(b'\n', 1)[1]  # 丢弃不完整首行，避免截断 UTF-8 字符后误判编码。
    # MFAAvalonia 的重定向控制台可能使用 Windows ANSI 编码（本机 cp936）。
    # 先识别完整 UTF-8，再用系统 ANSI，异常字节保留替换标记。
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode(locale.getencoding(), errors='replace')


@dataclass
class Launch:
    process: object
    record: dict


def capture_mumu_target(profile, *, for_startup=False):
    """启动前核对持久实例；就绪后另存运行身份，供后续关闭严格复核。"""
    data = json.loads((profile.executable.parent/'config/instances'/f'{profile.instance}.json').read_text(encoding='utf-8-sig'))
    device = data['AdbDevice']
    adb = Path(device['AdbPath'])
    if not adb.is_absolute():
        adb = profile.executable.parent/adb
    target, _ = mumu.inspect_target(adb.parent/'MuMuManager.exe', device['AdbSerial'], for_startup=for_startup)
    return dict(manager=str(target.manager), serial=target.serial, index=target.index, identity=target.identity)


def start(profile, store=STORE, *, close_mumu=True, quit_m9a=True, progress=None):
    """有副作用：确认后仅提交一次；恢复由上游执行，不另行重跑任务。"""
    if type(close_mumu) is not bool:
        raise ValueError('关闭 MuMu 偏好必须为布尔值')
    if type(quit_m9a) is not bool or (not quit_m9a and close_mumu):
        raise ValueError('保留 M9A 窗口时无法确认执行占用释放；请关闭 MuMu 自动关闭开关，或启用自动退出 M9A')
    current = inspect_profile(profile.executable, profile.instance)
    if current.fingerprint != profile.fingerprint:
        raise ValueError('上游配置已变化，请重新检查范围后确认')
    if current.start_blocker:
        raise ValueError(current.start_blocker)
    if related_processes(profile.executable):
        raise RuntimeError('已有 M9A/MFAA/CLI 或本安装 Agent，请先在上游确认结束并关闭')
    root = Path(store)
    root.mkdir(parents=True, exist_ok=True)
    request_id = uuid.uuid4().hex
    record = dict(request_id=request_id, executable=str(profile.executable), instance=profile.instance,
                  tasks=list(profile.tasks), created_at=datetime.now().astimezone().isoformat(),
                  state='unknown', process='尚未取得进程', exit_code=None, pid=None,
                  command=build_start_command(profile, quit_m9a=quit_m9a), manually_released=False,
                  config_fingerprint=profile.fingerprint,
                  quit_m9a=quit_m9a, selected_task_items=[dict(name=n, entry=e) for n,e in zip(profile.tasks, profile.task_entries)])
    record['emulator_shutdown'] = dict(enabled=close_mumu,
        status='waiting' if close_mumu else 'disabled',
        reason='等待本次执行会话结束及安全复核' if close_mumu else '用户选择保留模拟器')
    record['cleanup_policy'] = 'session-v1'
    record['close_mumu_on_finish'] = close_mumu  # 本次启动快照，人工补充关闭不改写原选择。
    # 与游戏目标分开记录。None 表示未确认，不能从 CLI/普通通知推成 True。
    record['execution_end'] = dict(started=None, ended=None, target_released=None,
        reason='等待核对本请求的日志、入口进程及执行占用')
    record['session_status'] = 'unknown'
    record['emulator_start'] = dict(status='waiting', reason='尚未检查模拟器就绪')
    # x 模式同时拦截本项目多个窗口；重启后仍保留未知任务占用。
    with (root / 'active.json').open('x', encoding='utf-8') as stream:
        json.dump(record, stream, ensure_ascii=False)
    path = _record_path(root, request_id)
    try:
        _write(path, record)
        # 先取得本项目独占保护，再启动模拟器；旧未知请求不会被本次预备操作绕过。
        record['mumu_start_target'] = capture_mumu_target(profile, for_startup=True)
        saved = record['mumu_start_target']
        if saved['index'] != '0':
            raise ValueError('当前仅授权使用 MuMu 实例 0，保存地址对应其他实例；未提交 M9A')
        target = mumu.Target(Path(saved['manager']), saved['serial'], saved['index'], saved['identity'])
        record['emulator_start'] = mumu.ensure_ready(target, target.manager.parent/'adb.exe', progress=progress)
        # 启动等待期间可能有外部程序/配置变化，提交前再检查一次。
        if inspect_profile(profile.executable, profile.instance).fingerprint != profile.fingerprint:
            raise ValueError('等待模拟器期间上游配置已变化，请重新检查范围；未提交 M9A')
        if related_processes(profile.executable):
            raise RuntimeError('等待模拟器期间出现 M9A/Agent 占用；未提交 M9A')
        # ginstance 是开机后新产生的运行标识；关闭快照不能使用开机前的值。
        record['mumu_target'] = capture_mumu_target(profile)
        _write(path, record)
        _write(root/'active.json', record)  # 持久化本次验证过的目标，供后续人工关闭复核。
        if progress:
            progress('模拟器已就绪，正在提交 M9A 已配置任务；不代表 M9A 已连接')
        with (root / f'{request_id}.log').open('ab') as output:
            process = subprocess.Popen(record['command'], cwd=profile.executable.parent,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except Exception as exc:
        # 此处未取得 Popen 实例，未启动；不删除其他请求的锁。
        if active_request(root)['request_id'] == request_id:
            (root / 'active.json').unlink()
        record.update(state='not_started', process=f'启动前失败：{exc}')
        if record['emulator_start']['status'] != 'ready':
            record['emulator_start'] = dict(status='failed', reason=str(exc))
        record['execution_end'].update(started=False, reason='未提交 M9A；未确认其他执行占用')
        if close_mumu:
            record['emulator_shutdown'].update(status='blocked', reason='任务未启动，保留模拟器')
        _write(path, record)
        raise
    record.update(pid=process.pid, process='入口进程已创建；任务状态未知')
    # 子进程已创建后保存失败不能释放占用或认定未启动。
    try:
        _write(path, record)
    except OSError as exc:
        record['error'] = f'请求记录暂未保存：{exc}'
    return Launch(process, record)


def _session_trace(record, store, *, output=None):
    """关联本次捕获日志。StopTask 记录的是处理停止前的队列状态。"""
    evidence = dict(started=None, normal=None, outcome='unknown', source='owned_console')
    failures = {}

    def unconfirmed(reason, **details):
        # 已关联的任务失败可解释本次异常，但不能证明队列终态或执行器退出。
        if failures:
            details['failed_tasks'] = list(failures)
            summary = '、'.join(failures) + '失败，最终状态待复核'
            causes = [detail for name, detail in failures.items() if detail != name]
            reason = '；'.join([summary, *causes, reason])
        return dict(evidence, reason=reason, **details)

    path = _record_path(store, record['request_id']).with_suffix('.log')
    try:
        if output is None:
            limit = 8 * 1024 * 1024
            with path.open('rb') as stream:
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError('本次捕获日志超过8MB，需人工核对')
            try:
                output = raw.decode('utf-8-sig')
            except UnicodeDecodeError:
                output = raw.decode(locale.getencoding())
        complete = output.endswith('\n')
        output = re.sub(r'\x1b\[[0-9;]*m', '', output)
        created = datetime.fromisoformat(record['created_at'])
        if created.tzinfo is None:
            raise ValueError('请求时间缺少时区')
        lines = output.splitlines()
        if ('当前 MFA 进程即将退出。' in output and any(marker in output for marker in (
                '检测到更新包中的主程序入口：', '准备重新启动应用：'))):
            before, _, after = output.partition('当前 MFA 进程即将退出。')
            original_args = [line for line in before.splitlines() if '启动参数：' in line]
            flags = ', [quit-after-run, ]' if record.get('quit_m9a', True) else ''
            restart_args = [line for line in after.splitlines() if '启动参数：' in line]
            no_resume = (len(original_args) == 1 and original_args[0].endswith(
                f'内容=[[instance, {record["instance"]}], [autostart, ]{flags}]')
                and '[op=ExecuteTaskQueue]' not in before
                and len(restart_args) == 1 and restart_args[0].endswith('启动参数：数量=0，内容=[]'))
            if no_resume:
                return dict(evidence, started=False, outcome='update_handoff', update_handoff=True,
                            reason='原入口未开始日常，更新后无启动参数；不会重发任务')
            return dict(evidence, outcome='update_handoff', update_handoff=True,
                        reason='日志记录 M9A 更新交接，重启后的进程未与本次入口关联；不会重发任务')
        quit_flag = ', [quit-after-run, ]' if record.get('quit_m9a', True) else ''
        args = [line for line in lines if '启动参数：' in line]
        version_headers = [line for line in lines if '程序版本：' in line]
        if (len(version_headers) > 1 or len(args) != 1 or not args[0].endswith(
                f'内容=[[instance, {record["instance"]}], [autostart, ]{quit_flag}]')):
            raise ValueError('缺少匹配实例的单次 CLI 启动头；不自动关联')
        if version_headers:
            version = version_headers[0].split('程序版本：', 1)[1].strip()
            if version:
                evidence.update(version=version, source=f'owned_console_{version}')
        command = [record['executable'], '--instance', record['instance'], '--autostart']
        if quit_flag:
            command.append('--quit-after-run')
        pid = record.get('pid')
        native_pids = {int(value) for value in re.findall(r'(?m)^\[[^\]\r\n]+\]\[[A-Z]{3}\]\[Px(\d+)\]', output)}
        if record.get('command') != command or type(pid) is not int or pid <= 0 or (native_pids and native_pids != {pid}):
            raise ValueError('本次 CLI 命令或日志 PID 无法关联原入口')
        headers = [*args, *version_headers]
        if any(not re.match(r'^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}\]\[INF\] ', line) for line in headers):
            raise ValueError('CLI 启动头缺少可信的时间与日志来源')
        header_end = max(lines.index(line) for line in headers)
        if '更新包包含核心程序文件，将按二合一路径处理' in output or '检测到更新包中的主程序入口：' in output:
            evidence['updating'] = True
        expected = [(item['name'], item['entry']) for item in record['selected_task_items']]
        if not expected or [name for name, _ in expected] != record['tasks']:
            raise ValueError('缺少本次保存的任务范围')
        if 'Unhandled exception' in output:
            return dict(evidence, outcome='interrupted', reason='本次入口记录了未处理异常')
        count = None
        entries = []
        begun = completed = 0
        wrapper = finished = rejected = closed = False
        stopping = False
        stop_reason = '上游已进入停止流程，最终结果未确认'
        terminal = None
        for index, line in enumerate(lines):
            prefix = re.match(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\]\[(INF|WRN)\] (.*)$', line)
            if not prefix:
                continue
            message = prefix[3]
            if prefix[2] == 'WRN' and '启动任务被拒绝：' not in message:
                continue
            when = datetime.strptime(prefix[1], '%Y-%m-%d %H:%M:%S.%f').replace(tzinfo=created.tzinfo)
            if when < created:
                raise ValueError('日志事件早于本次请求，关联不可信')
            instance = re.search(r'\[inst=[^\]]*/([^/\]]+)\]', message)
            if index <= header_end and (instance or message.endswith('应用已关闭')):
                raise ValueError('实例或关闭事件早于 CLI 启动头')
            if instance and instance[1] != record['instance']:
                # MFAA 初始化时会恢复其他保存实例的设备；这不是任务执行事件。
                # 仅排除已确认的 UI 恢复消息，其他实例的执行/停止事件仍拒绝。
                if '[src=UI][op=ChangeDevice]' in message:
                    continue
                if stopping and '[src=Worker][op=StopTask]' in message:
                    raise ValueError(stop_reason + '；另有其他实例的停止事件')
                raise ValueError('出现其他实例事件，禁止自动收尾')
            if ((instance and '[src=UI][op=StartTask]' in message and '启动任务被拒绝：' in message)
                    or message.endswith(f'命令行自动启动已跳过：实例 {record["instance"]} 正在运行')):
                if wrapper or rejected or closed:
                    raise ValueError('启动拒绝与执行事件冲突，无法确认结果')
                rejected = True
            if instance and '[src=Monitor][op=MonitorLog] 任务失败：' in message:
                detail = message.split('[op=MonitorLog] 任务失败：', 1)[1].strip()
                name = detail.partition('：')[0]
                if not wrapper or finished or name not in record['tasks']:
                    raise ValueError('上游报告任务失败，但无法关联到本次启用任务')
                failures[name] = detail
            if instance and '[src=Worker][op=ExecuteTaskQueue]' in message:
                if match := re.search(r'\] 准备执行任务队列：任务数量=(\d+)$', message):
                    if count is not None or wrapper:
                        raise ValueError('发现重复的队列范围')
                    count = int(match[1])
                elif match := re.search(r'\] \[任务管线合并\] 任务#(\d+) 名称=\[([^\]]+)\] 入口=\[([^\]]+)\] 参数=\[', message):
                    if count is None or wrapper or int(match[1]) != len(entries) + 1:
                        raise ValueError('任务范围日志顺序异常')
                    entries.append((match[2], match[3]))
                if message.endswith('>>> 任务 启动任务开始（异步）。'):
                    if wrapper or rejected or closed or terminal or stopping:
                        raise ValueError('出现多轮执行，不能确认本次范围')
                    if count != len(expected) or Counter(entries) != Counter(expected):
                        raise ValueError('队列任务范围与本次保存配置不匹配')
                    wrapper = True
                elif message.endswith('>>> 任务 队列任务开始（异步）。'):
                    if not wrapper or finished or terminal or stopping or closed or begun != completed:
                        raise ValueError('队列开始事件顺序冲突')
                    begun += 1
                    evidence['started'] = True
                elif message.endswith('>>> 任务 队列任务完成（异步）。'):
                    if begun != completed + 1 or finished or terminal or closed:
                        raise ValueError('队列返回事件顺序冲突')
                    completed += 1
                elif message.endswith('>>> 任务 启动任务完成（异步）。'):
                    if not begun or begun != completed or finished or terminal or closed:
                        raise ValueError('未确认实际执行或队列作业仍未返回')
                    finished = True
            elif instance and '[src=Worker][op=StopTask]' in message and '停止前状态：' in message:
                if terminal or closed:
                    raise ValueError('发现重复或越界的收尾状态')
                previous = message.rsplit('停止前状态：', 1)[1]
                if previous in ('NOT_STARTED', 'STOPPING'):
                    stopping = True
                else:
                    terminal = previous
            elif message.endswith('应用已关闭'):
                if closed:
                    raise ValueError('发现重复的应用关闭记录')
                closed = True
        if rejected and not wrapper and complete:
            return dict(evidence, started=False, normal=False, outcome='rejected', reason='本次实例明确拒绝启动，未观察到队列开始')
        if wrapper and closed and terminal in ('FAILED', 'STOPPED') and complete:
            outcome = terminal.lower()
            return dict(evidence, normal=False, outcome=outcome, jobs_returned=completed,
                        reason=('；'.join(failures.values()) or '上游队列报告失败')
                        if outcome == 'failed' else '上游队列已停止，发起原因未确认')
        if stopping:
            return unconfirmed(stop_reason, jobs_returned=completed)
        if (not (begun and begun == completed and finished and terminal == 'SUCCEEDED' and closed and complete)
                or completed < len(expected)):
            return unconfirmed('缺少执行、作业返回、收尾或应用关闭的完整事件序列')
        if failures:
            return dict(evidence, normal=False, outcome='failed', jobs_returned=completed,
                        reason='上游明确报告任务失败：' + '；'.join(failures.values()))
        if any(marker in output for marker in ('启动任务被拒绝', '命令行自动启动已跳过',
                                                             'Connection failed after all retries', '任务链执行异常：')):
            raise ValueError('成功终态与拒绝或异常记录冲突，保留现场')
        return dict(evidence, normal=True, outcome='succeeded', jobs_returned=completed,
                    reason='本次上游队列成功')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return unconfirmed(str(exc), start_conflict=bool(evidence.get('started')))


def _upstream_outcome(trace, exit_code):
    outcome = trace['outcome']
    if exit_code != 0 and outcome == 'succeeded':
        return 'interrupted'
    return outcome


def replay_result(record, store):
    """Refresh the display result from the exact request log without writing the record."""
    result = dict(record)
    if (record['state'] == 'unknown' and record['exit_code'] is not None
            and type(record.get('pid')) is int and record['pid'] > 0
            and record.get('entry_verified') is not False):
        trace = _session_trace(record, store)
        result.update(session_evidence=trace, upstream_outcome=_upstream_outcome(trace, record['exit_code']))
    return result


def read_summary_output(record, store=STORE):
    """读取确切请求的原始捕获日志，限制大小并兼容 Windows ANSI。"""
    try:
        path = _record_path(store, record['request_id']).with_suffix('.log')
        with open_shared_read(path) as stream:
            raw = stream.read(8*1024*1024 + 1)
        if len(raw) > 8*1024*1024:
            raise ValueError('日志过大')
        try:
            output = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            output = raw.decode(locale.getencoding())
        return output
    except (OSError, ValueError, TypeError, KeyError):
        return ''


def _auto_finish(launch, record, store, progress):
    """一次后台收尾；仍复用底层身份验证/指定实例关闭，不重发控制命令。"""
    path = _record_path(store, record['request_id'])
    saved = record.get('mumu_target')
    shutdown = record['emulator_shutdown']
    expected_exit = 0 if shutdown['enabled'] else record['exit_code']
    def guard():
        record['execution_end']['target_released'] = None
        active = active_request(store)
        if not active or any(active.get(key) != record.get(key) for key in (
                'request_id', 'executable', 'instance', 'command', 'config_fingerprint', 'tasks', 'selected_task_items',
                'quit_m9a', 'close_mumu_on_finish', 'mumu_target')):
            raise ValueError('当前请求、配置或目标保护不匹配，禁止自动收尾')
        if (type(record.get('pid')) is not int or record['pid'] != launch.process.pid
                or launch.process.poll() != expected_exit):
            raise RuntimeError('本次进程句柄或退出记录无法再次核实')
        if related_processes(record['executable']):
            record['session_status'] = 'waiting_agents'
            record['execution_end'].update(ended=None, reason='入口已退出，收尾复核时检测到 M9A/Agent 执行占用')
            raise RuntimeError('仍有已知 M9A/Agent 执行占用')
        record['execution_end']['target_released'] = True
    try:
        guard()
        if shutdown['enabled']:
            if (not isinstance(saved, dict) or saved.get('index') != '0'
                    or any(not isinstance(saved.get(k), str) or not saved[k]
                           for k in ['manager', 'serial', 'identity'])):
                raise ValueError('缺少本次实例0的可信运行身份快照')
            record['emulator_shutdown'] = dict(shutdown, attempted=True, automatic=True,
                status='closing', reason='会话事件和进程退出已确认，正在复核目标并关闭')
            _write(path, record)  # 控制前留痕；重启/写入异常均不自动再发命令。
            launch.record = record
            if progress:
                progress('执行会话已结束 · ' + outcome_label(record) + ' · 正在核对并关闭 MuMu 实例0')
            target = mumu.Target(Path(saved['manager']), saved['serial'], saved['index'], saved['identity'])
            result = mumu.shutdown_target(target, before_shutdown=guard)
            record['emulator_shutdown'] = dict(result, enabled=True, attempted=True, automatic=True)
            _write(path, record)  # 先保存关闭结果，再解除保护。
            if result['status'] not in ('stopped', 'already_stopped'):
                return
        guard()
        (Path(store)/'active.json').unlink()
        record['protection_released'] = True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        if record['emulator_shutdown']['status'] == 'closing':
            record['emulator_shutdown'].update(status='unknown', reason=str(exc))
        elif not record['emulator_shutdown'].get('attempted') and shutdown['enabled']:
            record['emulator_shutdown'] = dict(shutdown, attempted=True, automatic=True,
                                               status='blocked', reason=str(exc))
        record['error'] = f'自动收尾/解除保护未完成：{exc}'


def observe(launch, store=STORE, *, auto_cleanup=False, progress=None):
    """观察本窗口持有的进程；仅 GUI 执行模式显式启用后台自动收尾。"""
    if launch.record.get('protection_released'):
        return dict(launch.record, entry_output=read_entry_output(store, launch.record['request_id']))
    try:
        pid = launch.record.get('pid')
        process_known = type(pid) is int and pid == launch.process.pid
        code = launch.process.poll() if process_known else None
    except OSError:
        code, process_known = None, False
    record = dict(launch.record, exit_code=code, state='unknown',
                  entry_verified=process_known,
                  process='入口进程仍在' if code is None else '入口进程已退出')
    if not process_known:
        record['process'] = '入口进程状态无法确认；保留保护及模拟器'
    output = read_entry_output(store, record['request_id'])
    record['session_status'] = 'entry_running' if code is None and process_known else 'unknown'
    trace = _session_trace(record, store)
    record['session_evidence'] = trace
    record['upstream_outcome'] = _upstream_outcome(trace, code) if process_known and code is not None else 'unknown'
    end = dict(record.get('execution_end', {}), ended=None, target_released=None)
    end['started'] = trace['started']
    if not process_known:
        end['reason'] = '本次入口的进程句柄或身份无法核实；需人工核对当前占用'
    elif code is not None:
        try:
            occupants = related_processes(record['executable'])
            if occupants:
                record['session_status'] = 'waiting_agents'
                end['reason'] = '入口已退出，仍检测到 M9A/Agent 执行占用（PID ' + '、'.join(map(str, occupants)) + '）；未关联为本次执行'
            else:
                record['session_status'] = 'ended'
                end.update(ended=True, target_released=True, source='owned_process_exit+inventory',
                           reason='本次入口进程句柄已确认退出，未检测到已知 M9A/Agent；不代表日常成功')
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            end['reason'] = f'入口已退出，但执行占用无法核实：{exc}'
    record['execution_end'] = end
    shutdown = record.get('emulator_shutdown')
    can_finish = (shutdown and record.get('cleanup_policy') == 'session-v1'
                  and record.get('quit_m9a', True)
                  and record['session_status'] == 'ended'
                  and not trace.get('update_handoff')
                  and (shutdown['enabled'] is False or (record.get('close_mumu_on_finish') is True
                      and record['upstream_outcome'] == 'succeeded'))
                  and not record.get('manual_end_confirmed') and not record.get('protection_released'))
    if (shutdown and auto_cleanup and can_finish and not shutdown.get('attempted')
            and shutdown['status'] not in ('closing', 'stopped', 'already_stopped', 'failed', 'unknown')):
        _auto_finish(launch, record, store, progress)
    elif (shutdown and shutdown['enabled'] and code is not None and not record.get('manual_end_confirmed')
          and not shutdown.get('attempted') and shutdown['status'] not in ('stopped', 'already_stopped')):
        record['emulator_shutdown'] = dict(shutdown, status='blocked',
            reason='保留 MuMu：' + (trace['reason'] if trace['normal'] is not True else
                '进程退出/执行占用或自动处理条件未确认；入口退出不等于安全收尾'))
    # 仅观察本请求重定向输出，不从共享日志或退出码推断任务终态。
    if trace.get('update_handoff'):
        record['diagnostic'] = trace['reason']
    elif 'Connection failed after all retries' in output:
        record['diagnostic'] = ('M9A 报告连接恢复尝试已耗尽；不会再次提交任务；'
                                '请在上游核对连接和结束状态，启动请求结果未知')
    elif '启动任务被拒绝：未选择连接目标' in output:
        record['diagnostic'] = ('M9A 报告启动被拒绝：未选择连接目标；'
                                '未确认任务开始，启动请求结果未知')
    elif ('failed to get target rect for wait_freezes' in output
          and '[noti_ctx.name=StartUp]' in output):
        record['diagnostic'] = ('本次 M9A 日志含启动游戏 StartUp 取图错误；请在上游核对画面与任务状态。'
                                '该线索不能确定结束原因或整个日常结果；不会自动重跑')
    _write(_record_path(store, record['request_id']), record)
    launch.record = record
    return dict(record, entry_output=output)


def release_after_confirmation(request_id, store=STORE):
    """只释放本地重复启动保护，调用方必须先取得人工结束确认；不发送停止。"""
    active = active_request(store)
    if not active or active['request_id'] != request_id:
        raise ValueError('占用请求编号不匹配')
    if related_processes(active['executable']):
        raise RuntimeError('仍有 M9A/Agent 进程，不能解除保护')
    path = _record_path(store, request_id)
    record = json.loads(path.read_text(encoding='utf-8'))
    _validate_record(record)
    if record['request_id'] != request_id or record['executable'] != active['executable']:
        raise ValueError('请求记录身份冲突，不能解除保护')
    record.update(manually_released=True, state='unknown')
    record['session_status'] = 'ended'
    record['execution_end'] = dict(record.get('execution_end', {}), ended=True, target_released=True,
        source='manual_confirmation+inventory', reason='人工确认且未检测到已知执行占用；上游结果另行记录')
    _write(path, record)
    (Path(store) / 'active.json').unlink()
    return record


def close_after_confirmation(request_id, store=STORE):
    """仅供用户明确确认后调用；不释放占用锁，失败可核对后人工解除。"""
    expected_target = None
    last_check = {'clear': False}
    def guard():
        last_check['clear'] = False
        active = active_request(store)
        if not active or active['request_id'] != request_id:
            raise ValueError('当前占用请求不匹配，禁止关闭')
        if expected_target is not None and active.get('mumu_target') != expected_target:
            raise ValueError('占用记录的目标身份已变化，禁止关闭')
        if related_processes(active['executable']):
            raise RuntimeError('仍有 M9A/Agent 执行占用，禁止关闭')
        last_check['clear'] = True
        return active
    active = guard()
    path = _record_path(store, request_id)
    record = json.loads(path.read_text(encoding='utf-8'))
    _validate_record(record)
    if record['request_id'] != request_id or record['executable'] != active['executable']:
        raise ValueError('请求记录冲突，禁止关闭')
    saved = record.get('mumu_target')
    if not isinstance(saved, dict) or any(not isinstance(saved.get(k), str) or not saved[k]
                                        for k in ['manager', 'serial', 'index', 'identity']):
        raise ValueError('本次未保存可信 MuMu 身份，不能按新配置或猜测索引关闭')
    if saved != active.get('mumu_target'):
        raise ValueError('本次 MuMu 身份快照冲突，禁止关闭')
    expected_target = saved
    target = mumu.Target(Path(saved['manager']), saved['serial'], saved['index'], saved['identity'])
    record.update(session_status='ended', manual_end_confirmed=True)
    record['execution_end'] = dict(record.get('execution_end', {}), ended=True, target_released=True,
        source='manual_confirmation+inventory', reason='人工确认会话结束且未检测到已知执行占用；上游结果另行记录')
    record['emulator_shutdown'] = dict(enabled=True, status='closing', reason='人工确认后复核目标与执行占用')
    _write(path, record)
    result = mumu.shutdown_target(target, before_shutdown=guard)
    record['emulator_shutdown'] = dict(result, enabled=True)
    if not last_check['clear']:
        record['session_status'] = 'unknown'
        record['execution_end'].update(target_released=None, reason='关闭前执行占用复核未通过')
    _write(path, record)
    return dict(record, entry_output=read_entry_output(store, request_id))
