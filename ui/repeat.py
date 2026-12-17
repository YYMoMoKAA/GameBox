"""只读的本次派发依据。用户同意重试不改变任何历史结果或执行保护。"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path

from games import m9a_result, maaend, starrail, zzz_cli
from . import data


@dataclass(frozen=True)
class Previous:
    scope: tuple
    key: str = ''
    state: str = ''
    reason: str = ''

    @property
    def risk(self):
        return bool(self.key) and self.state not in ('succeeded', 'success', 'upstream_success')


def _rail(cli, now):
    root = Path(cli).resolve().parent
    hour = data.refresh_hour(cli)
    account = data.local_game_account()
    day = data.game_day(now, hour) if hour is not None else None
    scope = (root, day, hour, account, now.strftime('%z'))
    if hour is None:
        # 缺少配置时仍由原有单游戏前检处理，不能提前阻断其他游戏。
        if starrail.config_path(Path(cli)).is_file() and data.history_files(root):
            raise ValueError('无法确认上次日常所属游戏日，请核对刷新时间')
        return Previous(scope)
    if any(not folder.resolve().is_relative_to(root) for folder in starrail.run_directories(root)):
        raise ValueError('运行记录目录超出安装目录')
    candidates = []
    for key, path in data.history_files(root).items():
        resolved = path.resolve()
        if not resolved.is_relative_to(root) and not resolved.is_relative_to(data.archive_dir(root)):
            raise ValueError('运行记录路径异常')
        try:
            raw = json.loads(path.read_text(encoding='utf-8-sig'))
        except ValueError:
            # 旧的损坏记录不应永久妨碍新游戏日；同日编号不可当作无记录。
            if key[:8] < day.replace('-', ''):
                continue
            raise ValueError('今日运行记录不可读') from None
        if not isinstance(raw, dict):
            raise ValueError('运行记录格式异常')
        if raw.get('task') != 'routine' or raw.get('lock') != 'acquired':
            continue
        stamp = datetime.fromisoformat(str(raw.get('started_at')))
        if not stamp.tzinfo or raw.get('run_id') != key:
            raise ValueError('运行记录身份无法核实')
        if stamp > now or data.game_day(stamp.astimezone(now.tzinfo), hour) != day:
            continue
        saved = (data.read_game_close(root, key) or {}).get('summary_scope') or {}
        if isinstance(saved, dict) and account and saved.get('account') and saved['account'] != account:
            continue
        candidates.append((stamp, key))
    if not candidates:
        return Previous(scope)
    _, key = max(candidates)
    record = data.read_snapshot(cli, key, archive=False)
    if record['worker'] != 'exited':
        raise ValueError('原 worker 占用未确认释放')
    expected = dict(account=account, day=day, refresh_hour=hour, utc_offset=now.strftime('%z'))
    if record['daily_state'] == 'upstream_success' and (not account or record['summary_scope'] != expected):
        return Previous(scope, key, 'unknown', '本次运行账号或游戏日归属未核实')
    return Previous(scope, key, record['daily_state'], record['daily_reason'] or record['error'])


def previous(game, session, settings, *, now=None):
    now = now or datetime.now().astimezone()
    if game == 'starrail':
        return _rail(settings['cli'], now)
    if game == '1999':
        exe, instance = settings['executable'], settings['instance']
        result = m9a_result.read_today(exe, instance, session.store, now=now, for_start=True)
        scope = (Path(exe).resolve(), instance, result['day'])
        record = result['today']
        if not record:
            return Previous(scope)
        trace = record.get('session_evidence') or {}
        return Previous(scope, record['request_id'], record.get('upstream_outcome', 'unknown'),
                        trace.get('reason') or record.get('error') or '')

    now = now.astimezone(maaend.CHINA)
    zzz = game == 'zzz'
    # 两款游戏目前均以北京时间 04:00 换日。
    start = now.replace(hour=4, minute=0, second=0, microsecond=0)
    if start > now:
        start -= timedelta(days=1)
    day = start.date() if zzz else maaend.game_day(now)
    scope = (Path(settings['root' if zzz else 'executable']).resolve(), day)
    records = zzz_cli.history(session.cli.store) if zzz else session.cli.history()
    candidates = []
    for record in records:
        state = record.get('state', 'unknown')
        if zzz:
            if state in ('blocked', 'cancelled') and not record.get('pid'):
                continue  # 前检失败或取消提权，没有派发
            stamp = record.get('started_at') or record.get('requested_at')
        else:
            if (state in ('failed', 'stopped') and record.get('session_ended') is True
                    and not record.get('pid') and not record.get('started_at')):
                continue  # MaaEnd 在创建进程前拒绝或取消
            stamp = record.get('requested_at')
        stamp = datetime.fromisoformat(str(stamp))
        if not stamp.tzinfo:
            raise ValueError('请求时间无法核实')
        if start <= stamp <= now:
            candidates.append((stamp, record['request_id'], record))
    if not candidates:
        return Previous(scope)
    _, key, record = max(candidates)
    if zzz:
        state, reason = session.cli.result_for_display(settings['root'], record, start, now)
        if state == 'idle':
            state = 'unknown'
    else:
        state, reason = record.get('state', 'unknown'), record.get('error') or ''
    if record.get('session_ended') is not True or record.get('state') in ('starting', 'running'):
        raise ValueError('原会话尚未确认结束')
    return Previous(scope, key, state, reason)
