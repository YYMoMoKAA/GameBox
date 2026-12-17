"""MuMu 12 指定实例的启动、就绪检查及安全关闭；不判断游戏任务结果。"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

from . import open_timing


@dataclass(frozen=True)
class Target:
    manager: Path
    serial: str
    index: str
    identity: str


def _run(manager, args, timeout=10):
    return subprocess.run([str(manager), *args], cwd=manager.parent,
                          capture_output=True, timeout=timeout,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))


def _info(manager, index, timeout=10):
    reply = _run(manager, ['info', '-v', index], timeout)
    if reply.returncode:
        raise RuntimeError(f'MuMu 信息查询失败，退出码 {reply.returncode}')
    data = json.loads(reply.stdout.decode('utf-8-sig'))
    if (not isinstance(data, dict) or data.get('index') != index
            or type(data.get('error_code')) is not int or data['error_code'] != 0
            or type(data.get('is_process_started')) is not bool
            or type(data.get('is_android_started')) is not bool
            or type(data.get('created_timestamp')) is not int):
        raise ValueError('MuMu 实例信息缺失或不匹配')
    return data


def _verify_adb_endpoint(info, serial):
    if f"{info.get('adb_host_ip')}:{info.get('adb_port')}" != serial:
        raise ValueError('MuMu 当前报告的 ADB 地址与保存目标不匹配')


def _check_control_reply(reply, action):
    if reply.returncode:
        raise RuntimeError(f'{action}失败，退出码 {reply.returncode}')
    try:
        data = json.loads(reply.stdout)
    except ValueError:
        return  # 回执格式可能有差异，调用方仍须核验实际状态。
    if isinstance(data, dict):
        for field in ('errcode', 'error_code'):
            if field in data and data[field] not in (0, '0'):
                raise RuntimeError(f'{action}报告失败（{field}={data[field]}）')


def inspect_target(manager, serial, *, timeout=10, for_startup=False):
    """核实唯一 VM；启动检查使用持久身份，关闭仍绑定本次 ginstance。

    MuMu 每次启动会更新 ginstance，不能把它当成跨启动的实例标识。
    """
    manager = Path(manager).resolve()
    if manager.name.lower() != 'mumumanager.exe' or not manager.is_file():
        raise ValueError('MuMuManager.exe 不存在')
    match = re.fullmatch(r'127\.0\.0\.1:([0-9]+)', serial)
    if not match or not 0 < int(match[1]) < 65536:
        raise ValueError('只支持已保存的本地 MuMu ADB 地址')
    matches = []
    for folder in (manager.parent.parent/'vms').iterdir():
        index = re.fullmatch(r'.+-([0-9]+)', folder.name)
        config = folder/'configs/vm_config.json'
        if not folder.is_dir() or not index or not config.is_file():
            continue
        vm = json.loads(config.read_text(encoding='utf-8-sig'))['vm']
        if str(vm['nat']['port_forward']['adb']['host_port']) == match[1]:
            matches.append((index[1], config.resolve(), vm['ginstance']))
    if len(matches) != 1:
        raise ValueError('ADB 地址未匹配唯一 MuMu 实例')
    index, config, instance = matches[0]
    data = _info(manager, index, timeout)
    identity = hashlib.sha256(json.dumps([str(config),
        'startup-v1' if for_startup else instance, data['created_timestamp'],
        hashlib.sha256(manager.read_bytes()).hexdigest()]).encode()).hexdigest()
    return Target(manager, serial, index, identity), data


def ensure_ready(target, adb, *, timeout=180, progress=None, before_change=None, adb_prefix=()):
    """有副作用：至多启动一次指定实例，有限连接其 ADB；不启动游戏。

    target 必须来自 inspect_target(for_startup=True)，允许本次开机更新 ginstance。
    官方 info 确认 Android 就绪后，以精确 serial 的 get-state=device 核实 ADB。
    connect 回执和轮询间隔均不是就绪证据；失败不关闭模拟器或重跑任务。
    """
    if timeout <= 0:
        raise ValueError('启动就绪超时必须为正数')
    adb = Path(adb).resolve()
    if not adb.is_file() or adb.parent != target.manager.parent:
        raise ValueError('必须使用目标 MuMu 安装中的 ADB 程序')
    deadline = time.monotonic() + timeout
    notify = progress or (lambda message: None)
    reason = 'Android 尚未就绪'

    def budget(limit=10):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f'MuMu 就绪检查超时：{reason}；保留模拟器')
        return min(limit, remaining)

    def inspect():
        current, info = inspect_target(target.manager, target.serial, timeout=budget(), for_startup=True)
        if current != target:
            raise ValueError('MuMu 实例身份或 ADB 地址对应关系已变化')
        if info['is_android_started'] and not info['is_process_started']:
            raise ValueError('MuMu 运行标记矛盾')
        return info

    def adb_command(*args):
        if before_change:
            before_change()
        return subprocess.run([str(adb), *adb_prefix, *args], cwd=adb.parent, capture_output=True,
                              timeout=budget(5),
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))

    notify('正在检查指定 MuMu 实例')
    info = inspect()
    if not info['is_process_started'] and before_change:
        before_change()
        info = inspect()
    launched = not info['is_process_started']
    if launched:
        notify(f'正在启动 MuMu 实例 {target.index}')
        open_timing.mark('host_launch_requested')
        reply = _run(target.manager, ['control', '-v', target.index, 'launch'], budget())
        open_timing.mark('host_launch_returned')
        _check_control_reply(reply, 'MuMu 启动命令')
    notify('等待 MuMu Android 及指定 ADB 设备就绪')
    connects = 0
    last_connect = float('-inf')
    reason = 'Android 尚未就绪'
    while True:
        info = inspect()
        if info['is_process_started'] and info['is_android_started']:
            if before_change:
                _verify_adb_endpoint(info, target.serial)
            # 只连接这一地址；最多三次、间隔至少五秒，不重启 ADB 服务。
            if connects < 3 and time.monotonic() - last_connect >= 5:
                last_connect = time.monotonic()
                connects += 1
                try:
                    adb_command('connect', target.serial)
                except subprocess.TimeoutExpired:
                    pass  # 回执不决定在线状态，仍须 get-state 验证。
            try:
                state = adb_command('-s', target.serial, 'get-state')
                if state.returncode == 0 and state.stdout.strip() == b'device':
                    final = inspect()
                    if final['is_process_started'] and final['is_android_started']:
                        if before_change:
                            _verify_adb_endpoint(final, target.serial)
                        open_timing.mark('host_ready')
                        notify('MuMu 与 ADB 已就绪')
                        return dict(status='ready', launched=launched, index=target.index,
                                    serial=target.serial, adb_connect_attempts=connects)
                reason = '指定 ADB 设备尚未在线（不含 M9A 连接状态）'
            except subprocess.TimeoutExpired:
                reason = '指定 ADB 状态查询超时'
        else:
            reason = 'Android 尚未就绪'
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f'MuMu 就绪检查超时：{reason}；保留模拟器')
        time.sleep(min(1, remaining))


def shutdown_target(target, *, timeout=20, before_shutdown=None):
    """有副作用：由已核实安全结束的会话或人工确认调用，继续核实目标与占用。

    仅发一次关闭，轮询只是验证状态；退出码 0 不代表实例已停止。
    """
    if timeout <= 0:
        raise ValueError('关闭超时必须为正数')
    result = dict(status='unknown', reason='', index=target.index, exit_code=None)
    try:
        current, info = inspect_target(target.manager, target.serial)
        if current != target:
            raise ValueError('MuMu 目标身份已变化，禁止关闭')
        if before_shutdown is not None:
            before_shutdown()
        if not info['is_process_started'] and not info['is_android_started']:
            return dict(result, status='already_stopped', reason='对应实例已停止，未发送关闭命令')
        reply = _run(target.manager, ['control', '-v', target.index, 'shutdown'], timeout)
        result['exit_code'] = reply.returncode
        if reply.returncode:
            return dict(result, status='failed', reason='官方关闭命令失败；未重复发送')
        deadline = time.monotonic() + timeout
        while True:
            current, info = inspect_target(target.manager, target.serial)
            if current != target:
                raise ValueError('关闭验证时目标身份变化')
            if not info['is_process_started'] and not info['is_android_started']:
                return dict(result, status='stopped', reason='官方 info 已确认对应实例停止')
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return dict(result, reason='关闭验证超时，实例尚未确认停止；不重试或强杀')
            time.sleep(min(.5, remaining))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        return dict(result, reason=str(exc))
