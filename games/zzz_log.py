"""按文件身份、进程时间和上游标记核对一条龙共享日志。"""
from datetime import datetime
import os
from pathlib import Path
import re

from .file_access import open_shared_read
from .zzz_support import AdapterError


TASKS = {
    'email': '邮件', 'daily_signin': '每日签到', 'random_play': '录像店营业',
    'coffee': '咖啡店', 'charge_plan': '体力刷本', 'engagement_reward': '活跃度奖励',
    'ridu_weekly': '丽都周纪', 'city_fund': '丽都城募',
}
APP_IDS = {name: app for app, name in TASKS.items()}
APP_IDS['每日抽签'] = 'daily_signin'


def _task_name(name):
    name = name.removesuffix(' (领奖励)')
    return TASKS.get(APP_IDS.get(name), name)


STATUS = {'running': '进行中', 'success': '流程完成', 'failed': '失败',
          'stopped': '已停止', 'skipped': '跳过', 'unknown': '未知', 'disabled': '未启用'}
ROTATED = re.compile(r'log\.txt\.(\d{4}-\d{2}-\d{2})')
HEADER = re.compile(r'^\[(\d{2}:\d{2}:\d{2}\.\d{3})\] \[([^ ]+) \d+\] \[[A-Z]+\]: (.*)$')
OPERATION = re.compile(r'指令\[ (.+?) \] (节点 |执行成功 返回状态 |执行失败 返回状态 )(.*)')
GROUP = '执行应用组 one_dragon'
MAX_BYTES = 16 * 1024 * 1024
FETCH_IMPORT = '开始导入临时 Git 仓库: '


def _files(folder):
    dated = sorted(path for path in folder.glob('log.txt.*') if ROTATED.fullmatch(path.name))
    active = folder / 'log.txt'
    return dated + ([active] if active.exists() else [])


def _stamp(stream):
    stat = os.fstat(stream.fileno())
    if not stat.st_ino:
        raise AdapterError('无法核对上游日志文件身份')
    return (stat.st_dev, stat.st_ino), stat


class LogWindow:
    def __init__(self, folder, *, historical=False):
        self.folder = folder
        self.anchor = None
        self.older = set()
        self.historical = historical
        if historical:
            return
        for path in _files(folder):
            with open_shared_read(path) as stream:
                identity, stat = _stamp(stream)
                if path.name == 'log.txt':
                    stream.seek(max(0, stat.st_size - 256))
                    tail = stream.read(min(256, stat.st_size))
                    if tail and not tail.endswith(b'\n'):
                        raise AdapterError('上游日志当前有未写完的行，无法建立边界')
                    self.anchor = identity, stat.st_size, tail
                else:
                    self.older.add(identity)

    def read(self, start, end):
        """保留当前锚点之后的完整行；锚点被轮换时按原文件身份续读。"""
        anchor_seen = self.anchor is None
        rows, size, previous = [], 0, None
        lower = start.replace(microsecond=start.microsecond // 1000 * 1000)
        first_day = lower.astimezone().date().isoformat()
        last_day = end.astimezone().date().isoformat()
        for path in _files(self.folder):
            with open_shared_read(path) as stream:
                identity, stat = _stamp(stream)
                if identity in self.older:
                    continue
                rotated = ROTATED.fullmatch(path.name)
                day = rotated[1] if rotated else datetime.fromtimestamp(stat.st_mtime).date().isoformat()
                if self.historical and not first_day <= day <= last_day:
                    continue
                offset = 0
                if self.anchor and identity == self.anchor[0]:
                    anchor_seen = True
                    _, offset, tail = self.anchor
                    stream.seek(offset - len(tail))
                    if stat.st_size < offset or stream.read(len(tail)) != tail:
                        raise AdapterError('上游日志被截断或重写')
                if not anchor_seen:
                    raise AdapterError('本次日志起点已轮换丢失')
                size += stat.st_size - offset
                if size > MAX_BYTES:
                    raise AdapterError('本次日志超出可核对范围')
                raw = stream.read(stat.st_size - offset)
                # 读取过程中新写入的不完整行留待下次观察。
                if not raw.endswith(b'\n'):
                    raw = raw[:raw.rfind(b'\n') + 1]
                for line in raw.decode('utf-8', errors='replace').splitlines():
                    match = HEADER.fullmatch(line)
                    if not match:
                        if rows and previous is not None and lower <= previous <= end:
                            rows[-1][2].append(line)
                        continue
                    stamp = datetime.fromisoformat(day + 'T' + match[1]).astimezone()
                    if previous is not None and stamp < previous:
                        raise AdapterError('上游日志时间顺序冲突')
                    previous = stamp
                    if lower <= stamp <= end:
                        rows.append([match[2], match[3], [line]])
        if not anchor_seen:
            raise AdapterError('本次日志起点已轮换丢失')
        return rows


def _launcher_import(rows, root, pid):
    """在共享日志中核对实例参数之前由 RuntimeLauncher 写出的 PID。"""
    imports = [(i, Path(msg[len(FETCH_IMPORT):])) for i, (file, msg, _) in enumerate(rows)
               if file == 'git_service.py' and msg.startswith(FETCH_IMPORT)]
    if len(imports) != 1:
        return None
    index, path = imports[0]
    if (path.parent == root / '.install' / 'git_fetch_tmp'
            and re.fullmatch(rf'fetch_{pid}_[a-z0-9_]+', path.name)
            and any(file == 'runtime_launcher.py' and msg.startswith('OneDragon 集成启动器 ')
                    for file, msg, _ in rows[:index])):
        return index
    return None


def matches_launcher(rows, root, pid):
    index = _launcher_import(rows, root, pid)
    return index is not None and any(file == 'application_launcher.py' and msg == '指定运行实例: [1]'
                                     for file, msg, _ in rows[index+1:])


def startup_archive(rows, root, pid):
    """仅用于无实例标记的启动诊断，不能作为执行证据。"""
    starts = [i for i, (file, msg, _) in enumerate(rows)
              if file == 'runtime_launcher.py' and msg.startswith('OneDragon 集成启动器 ')]
    index = _launcher_import(rows, root, pid)
    if len(starts) != 1 or index is None:
        return '', '启动日志缺失或无法关联本次进程'
    segment = rows[starts[0]:]
    if any(file not in ('runtime_launcher.py', 'git_service.py') for file, _, _ in segment):
        return '', '启动日志夹杂其他来源，归属无法确认'
    updated = any(file == 'runtime_launcher.py' and msg == '更新完成' for file, msg, _ in rows[index+1:])
    reason = '上游更新完成，未确认日常开始' if updated else '启动器已退出，未确认日常开始'
    return '\n'.join(line for _, _, lines in segment for line in lines) + '\n', reason


def incomplete_reason(rows):
    group_started = advanced = False
    events = iter(rows)
    for file, msg, _ in events:
        if file == 'application_launcher.py' and msg == '指定运行实例: [1]':
            break
    else:
        return '未确认日常开始'
    for file, msg, _ in events:
        op = OPERATION.fullmatch(msg) if file == 'operation.py' else None
        if not op or op[1] != GROUP:
            continue
        if op[2] != '节点 ':
            return '应用组已返回，缺少一条龙最终结果'
        group_started = True
        if op[3] == '执行应用 -> 执行应用 返回状态 下一个':
            advanced = True
    if advanced:
        return '已有应用推进记录，缺少应用组终态'
    return '日常执行中断，缺少最终结果' if group_started else '实例已指定，未确认日常开始'


def summarize(rows, enabled=(), *, include_disabled=False, live=False):
    """仅接受唯一的 CLI 启动、实例参数与默认组边界。"""
    startup = [i for i, (file, msg, _) in enumerate(rows)
               if file == 'runtime_launcher.py' and msg.startswith('OneDragon 集成启动器 ')]
    instance = [i for i, (file, msg, _) in enumerate(rows)
                if file == 'application_launcher.py' and msg.startswith('指定运行实例:')]
    if len(startup) > 1 or len(instance) > 1 or any(
        file == 'one_dragon_run_interface.py'
        or (file == 'one_dragon_context.py' and msg.startswith('开始加载实例配置 ')
            and msg != '开始加载实例配置 1')
        for file, msg, _ in rows
    ):
        raise AdapterError('日志发现其他启动、GUI 或账号实例，无法关联本次执行')
    if not startup or not instance:
        return None, {}, ''
    if startup[0] >= instance[0] or rows[instance[0]][1] != '指定运行实例: [1]':
        raise AdapterError('日志中的 CLI 实例范围或启动顺序不匹配')

    group = None
    finished = None
    tasks = {}
    for file, msg, _ in rows[instance[0]+1:]:
        op = OPERATION.fullmatch(msg) if file == 'operation.py' else None
        if op is None:
            continue
        name, event, detail = op.groups()
        if name == GROUP:
            if group in ('success', 'failed') or finished:
                raise AdapterError('发现重复或冲突的默认组边界')
            group = {'执行成功 返回状态 ': 'success', '执行失败 返回状态 ': 'failed'}.get(event, 'running')
            if group == 'success' and detail != '全部结束':
                raise AdapterError('默认组结束状态不匹配')
            if event == '节点 ' and ' 返回状态 应用' in detail:
                disposition = detail.split(' 返回状态 ', 1)[1]
                for prefix, status in (('应用已完成 ', 'skipped'), ('应用未启用 ', 'disabled')):
                    if disposition.startswith(prefix):
                        _set_task(tasks, disposition[len(prefix):], status)
        elif name == '一条龙' and event != '节点 ':
            if finished:
                raise AdapterError('发现多个一条龙终态')
            if event.startswith('执行成功'):
                if detail != '全部结束' or group != 'success':
                    raise AdapterError('一条龙成功缺少匹配的默认组终态')
                finished = 'success'
            else:
                finished = 'stopped' if detail == '人工结束' else 'failed'
        elif _task_name(name) in TASKS.values():
            if group != 'running' or finished:
                raise AdapterError('发现默认组范围以外的日常任务日志')
            status = ('running' if event == '节点 ' else 'success' if event.startswith('执行成功')
                      else 'stopped' if detail == '人工结束' else 'failed')
            _set_task(tasks, name, status)
    results = {name: tasks.get(name, 'unknown') for app, name in TASKS.items()
               if (include_disabled or tasks.get(name) != 'disabled') and (name in tasks or (group and app in enabled))}
    if finished:
        results = {name: 'unknown' if state == 'running' else state for name, state in results.items()}
    raw = '\n'.join(line for _, _, lines in rows[startup[0]:] for line in lines) + '\n'
    return finished or ('running' if live and group == 'running' else None), results, raw


def _set_task(tasks, name, state):
    name = _task_name(name)
    if name not in TASKS.values():
        return
    previous = tasks.get(name)
    if previous not in (None, 'running'):
        tasks[name] = 'unknown'
    else:
        tasks[name] = state


def daily_result(rows, state, enabled=None):
    """Distinguish direct application outcomes from nested retryable operations."""
    observed_ids = set()
    failures = []
    last_terminal = None
    in_group = paused = ambiguous = manual_stop = False
    group_failure = ''
    engagement_incomplete = False
    for file, message, _ in rows:
        if file == 'application_run_context.py' and message in ('暂停运行', '恢复运行'):
            paused = message == '暂停运行'
        op = OPERATION.fullmatch(message) if file == 'operation.py' else None
        if not op:
            continue
        name, event, detail = op.groups()
        name = _task_name(name)
        if name == GROUP:
            if in_group and detail == '执行应用 -> 执行应用 返回状态 下一个':
                if last_terminal is not None:
                    app, result, reason = last_terminal
                    app_id = APP_IDS.get(app)
                    ambiguous |= app_id in observed_ids
                    observed_ids.add(app_id)
                    if result == 'failed':
                        failures.append((app, reason))
                    manual_stop |= result == 'failed' and reason == '人工结束'
                else:
                    ambiguous = True
                last_terminal = None
                engagement_incomplete = False
            elif event == '节点 ' and (detail.startswith('执行应用 -> 执行应用 返回状态 ')
                                    or detail.startswith('获取应用组配置 -> 执行应用 返回状态 应用已完成 ')):
                disposition = detail.split(' -> 执行应用 返回状态 ', 1)[1]
                if disposition.startswith('应用已完成 '):
                    app_id = APP_IDS.get(_task_name(disposition.removeprefix('应用已完成 ')))
                    ambiguous |= app_id in observed_ids
                    observed_ids.add(app_id)
                if disposition != '全部结束' and not disposition.startswith(('应用已完成 ', '应用未启用 ')):
                    ambiguous = True
                if last_terminal is not None and last_terminal[0] in TASKS.values() and last_terminal[1] == 'failed':
                    ambiguous = True
                last_terminal = None
                engagement_incomplete = False
            elif event == '执行失败 返回状态 ':
                group_failure = detail
            in_group = event == '节点 '
        elif name == '一条龙' and event != '节点 ':
            if event == '执行失败 返回状态 ' and not group_failure:
                group_failure = detail
            break
        elif in_group:
            if event != '节点 ':
                if name == TASKS['engagement_reward'] and detail == '失败' and engagement_incomplete:
                    detail = '上游识别到活跃度未满'
                last_terminal = name, 'success' if event.startswith('执行成功') else 'failed', detail
            elif name == TASKS['engagement_reward'] and detail == '查看奖励结果 -> 识别活跃度 返回状态 活跃度未满':
                engagement_incomplete = True
    if state == 'stopped' or manual_stop:
        return 'stopped', '一条龙报告人工结束'
    if state == 'failed' and last_terminal and last_terminal[1] == 'failed' and last_terminal[0] in TASKS.values():
        failures.append((last_terminal[0], last_terminal[2]))
    if failures:
        return 'failed', '；'.join(f'{app}：{reason}' for app, reason in failures)
    if state == 'failed':
        return state, group_failure or '一条龙报告执行失败'
    if state == 'success':
        if paused:
            return 'unknown', '一条龙暂停后缺少恢复证据'
        if ambiguous or (last_terminal and last_terminal[0] in TASKS.values() and last_terminal[1] == 'failed'):
            return 'unknown', '无法核实默认应用组推进记录'
        if enabled is not None and (not enabled or any(app not in TASKS for app in enabled)
                                    or observed_ids != set(enabled)):
            return 'unknown', '默认应用组执行范围无法核实'
    return state, ''


# Default-group factory declarations and GroupApplication protocol at cf106bf4.
LEGACY_SCOPE_COMMIT = 'cf106bf4aff520f51da3f2c5bbc41b72db835f2f'
LEGACY_GROUP_APPS = {
    **APP_IDS, '零号业绩速刷': 'hollow_eval_speed', '兑换码': 'redemption_code',
    '迷失之地': 'lost_void', '恶名狩猎': 'notorious_hunt', '枯萎之都': 'withered_domain',
    '式舆防卫战': 'shiyu_defense', '情报板': 'intel_board', '随便观': 'suibian_temple',
    '锄大地': 'world_patrol', '真·拿命验收[即将移除请转插件]': 'life_on_line',
    '驱动盘拆解': 'drive_disc_dismantle', '通知': 'notify',
}
LEGACY_GROUP_OPEN = '检测游戏窗口 -> 获取应用组配置 返回状态 成功'
LEGACY_GROUP_STEP = '执行应用 -> 执行应用 返回状态 '
LEGACY_GROUP_CLOSE = '执行应用 -> 所有应用完成后 返回状态 全部结束'


def legacy_archive_scope(rows):
    # Between group steps the first operation is the application entry, and
    # the last operation before "下一个" is its return, after its nested operations.
    seen, enabled = set(), set()
    first = last = None
    direct_returns = 0
    phase = 'before'
    for file, message, _ in rows:
        op = OPERATION.fullmatch(message) if file == 'operation.py' else None
        if not op:
            continue
        name, event, detail = op.groups()
        if name != GROUP:
            if phase in ('first', 'steps'):
                last = _task_name(name), event
                first = first or last
                if last[0] == first[0] and event != '节点 ':
                    direct_returns += 1
            continue
        if phase == 'before':
            if event == '节点 ' and detail == LEGACY_GROUP_OPEN:
                phase = 'first'
            continue
        if phase == 'after' and event == '节点 ' and detail == LEGACY_GROUP_CLOSE:
            phase = 'closing'
            continue
        if phase == 'closing' and event == '执行成功 返回状态 ' and detail == '全部结束':
            phase = 'closed'
            continue
        if phase not in ('first', 'steps') or event != '节点 ':
            raise AdapterError('默认应用组推进或终态不完整')
        prefix = '获取应用组配置 -> 执行应用 返回状态 ' if phase == 'first' else LEGACY_GROUP_STEP
        if not detail.startswith(prefix):
            raise AdapterError('默认应用组推进顺序不匹配')
        phase = 'steps'
        disposition = detail[len(prefix):]
        if disposition == '全部结束' and first is None:
            phase = 'after'
            continue
        if disposition == '下一个':
            if (not first or first[1] != '节点 ' or not last or first[0] != last[0]
                    or direct_returns != 1 or last[1] not in ('执行成功 返回状态 ', '执行失败 返回状态 ')):
                raise AdapterError('缺少直属应用开始或终态证据')
            app_id = LEGACY_GROUP_APPS.get(last[0])
            if app_id not in TASKS:
                raise AdapterError('存在无法核实的直属应用')
            enabled.add(app_id)
        else:
            kind, _, app_name = disposition.partition(' ')
            if first is not None or kind not in ('应用未启用', '应用已完成'):
                raise AdapterError('默认应用组出现无法核实的应用状态')
            app_id = LEGACY_GROUP_APPS.get(_task_name(app_name))
            if kind == '应用已完成':
                if app_id not in TASKS:
                    raise AdapterError('存在无法核实的已启用应用')
                enabled.add(app_id)
        if app_id is None or app_id in seen:
            raise AdapterError('默认应用组有未知或重复推进的应用')
        seen.add(app_id)
        first = last = None
        direct_returns = 0
    if phase != 'closed' or seen != set(LEGACY_GROUP_APPS.values()) or not enabled:
        raise AdapterError('归档日志未覆盖完整的默认应用组及启用范围')
    return enabled


def format_tasks(tasks):
    return '\n'.join(f'{name} · {STATUS.get(state, "未知")}' for name, state in tasks.items())
