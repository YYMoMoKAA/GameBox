"""三月七日志中的明确任务结果和历史副本信息。"""
from datetime import datetime, timedelta
import re


def dungeons_from_log(log, *, task, trusted=True):
    """只取本次明确开始刷且进入战斗的名称，不使用当前配置反推历史。"""
    if not trusted or task not in ('routine', 'daily'):
        return []
    result, source, target, pending = [], None, None, None
    for raw in log.splitlines():
        raw = re.sub(r'\x1b\[[0-9;]*m', '', raw)
        entry = re.match(r'^\d{4}-\d{2}-\d{2} .*? \| (?:INFO|WARNING|ERROR) \| (.*)$', raw)
        message = entry[1].strip() if entry else raw.strip(' +-=|\t')
        start = re.fullmatch(r'开始刷(.+)，总计\d+轮，每轮包含\d+次', message)
        selected = re.fullmatch(r'使用培养目标副本: (.+)', message)
        if start:
            name = start[1]
            pending = dict(name=name, source=source if source == '自定义' or name == target else None)
        elif selected:
            source, target = '培养目标', selected[1]
        elif message == '培养目标仅识别到侵蚀隧洞/饰品提取，按配置回退至自定义副本':
            source, target = '自定义', None
        elif message == '完成' or message.startswith('开始'):
            source, target, pending = None, None, None
        elif message in ('进入战斗', '战斗完成') and pending and pending not in result:
            result.append(pending)
    return result


def game_day(stamp, refresh_hour):
    return (stamp - timedelta(hours=refresh_hour)).date().isoformat()


def routine_result(log, state, error, *, complete):
    """Use routine's run record and explicit task-level outcomes from its own log."""
    if state not in ('upstream_success', 'stopped'):
        return state, error
    if not complete:
        if state == 'upstream_success':
            return 'unknown', '本次运行日志缺失或不完整'
        return state, error

    failures = {}
    stop_note = ''
    for raw in log.splitlines():
        line = re.sub(r'\x1b\[[0-9;]*m', '', raw)
        entry = re.fullmatch(r'\d{4}-\d{2}-\d{2} .*? \| (INFO|WARNING|ERROR|CRITICAL) \| (.*)', line)
        if not entry:
            continue
        level, message = entry.groups()
        if level == 'WARNING' and (message.startswith('收到停止指令：')
                                   or message == '任务已按停止指令结束'):
            stop_note = message
        if state == 'stopped':
            continue
        if level in ('ERROR', 'CRITICAL'):
            if match := re.fullmatch(r'(每日实训|清体力)失败[：:]\s*(.+)', message):
                failures[match[1]] = match[2]
            elif match := re.fullmatch(r'(每日实训|兑换码|日常准备)未完成', message):
                failures.setdefault(match[1], message)
        elif level == 'INFO' and message == '每日实训已完成':
            failures.pop('每日实训', None)
    if state == 'stopped':
        return state, stop_note or error
    if stop_note:
        return 'unknown', '停止指令记录与上游成功终态不一致，需复核'
    if failures:
        detail = '；'.join(f'{name}：{reason}' for name, reason in failures.items())
        return 'failed', detail
    return state, error
