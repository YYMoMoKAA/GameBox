"""针对历史选择项的只读检查。结果仅用于当前窗口的展示。"""
from pathlib import Path

from games import m9a, starrail, zzz_cli, zzz_support
from .data import LABELS, archive_dir, read_snapshot


CHECKED = '已检查，结果仍未知'


def identity(game, record):
    return game, record.get('run_id' if game == 'starrail' else 'request_id')


def eligible(game, record):
    if not record or not identity(game, record)[1]:
        return False
    if game == 'starrail':
        return (record.get('task') == 'routine' and record.get('lock_acquired')
                and record.get('daily_state', record.get('state')) == 'unknown')
    if record.get('state') != 'unknown':
        return False
    if game == 'zzz':
        return record.get('session_ended') is True and not record.get('recovery')
    return (record.get('upstream_outcome') == 'unknown' and record.get('exit_code') is not None
            and record.get('entry_verified') is not False and type(record.get('pid')) is int and record['pid'] > 0)


def stamp(game, source, key):
    # 只决定是否重新开放按钮，绝不用于证明执行结果。
    if game == 'starrail':
        root = Path(source).parent
        folders = (*starrail.run_directories(root), archive_dir(root))
    else:
        folders = (source.store / 'requests' if game == 'zzz' else Path(source),)
    files = []
    for folder in folders:
        for ext in ('.json', '.log'):
            path = folder / (key + ext)
            try:
                info = path.stat()
                files.append((path, info.st_size, info.st_mtime_ns))
            except OSError:
                files.append((path, None))
    return tuple(files)


def missing_evidence(game, source, key):
    available = {path.suffix for path, size, *_ in stamp(game, source, key) if size}
    if '.json' not in available:
        return '原请求记录缺失或不可读'
    if game != 'starrail' and '.log' not in available:
        return '缺少可读取的独立执行日志'
    return ''


def read(game, source, record):
    _, key = identity(game, record)
    if game == 'zzz':
        try:
            request_id, state, reason = source.review_archived_result(key)
            if request_id != key:
                raise ValueError('原请求编号不匹配')
        except zzz_support.AdapterError as exc:
            # 会话保护属于临时限制，不能缓存为历史证据缺失。
            if source.protected or source.process is not None:
                raise
            return 'unknown', str(exc), None
        return state, reason or zzz_cli.LABELS[state], None
    if game == 'starrail':
        fresh = read_snapshot(source, key, archive=False)
        if fresh.get('record_unreadable'):
            raise ValueError(fresh.get('error') or '运行记录不可读')
        if (fresh.get('run_id') != key or fresh.get('task') != 'routine' or not fresh.get('lock_acquired')
                or any(fresh.get(k) != record.get(k) for k in ('started_at', 'summary_scope'))):
            raise ValueError('运行编号、时间、执行锁或账号与游戏日不匹配')
        state = fresh.get('daily_state', fresh['state'])
        return state, fresh.get('daily_reason') or fresh.get('error') or LABELS[state], fresh
    fresh = m9a.read_saved_record(m9a._record_path(source, key))
    m9a._validate_record(fresh)
    if any(fresh.get(k) != record.get(k) for k in ('request_id', 'instance', 'executable', 'created_at', 'pid')):
        raise ValueError('原请求、实例或进程身份不匹配')
    fresh = m9a.replay_result(fresh, source)
    trace = fresh.get('session_evidence') or {}
    reason = trace.get('reason') or fresh.get('error') or '缺少可信的整体结束记录'
    if fresh.get('upstream_outcome') == 'unknown' and trace.get('failed_tasks'):
        reason = '确认' + '、'.join(trace['failed_tasks']) + '失败，缺少可信的整体结束记录'
    if fresh.get('upstream_outcome') == 'unknown' and trace == record.get('session_evidence'):
        reason = '未发现新的有效证据。' + reason
    return fresh.get('upstream_outcome', 'unknown'), reason, fresh
