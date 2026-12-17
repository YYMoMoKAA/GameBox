"""读取国服游戏日内最近一次 M9A 请求。"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from . import m9a

CHINA = timezone(timedelta(hours=8))
RESET = timedelta(hours=5)


def day_start(now):
    local = now.astimezone(CHINA) - RESET
    return local.replace(hour=0, minute=0, second=0, microsecond=0) + RESET


def read_today(executable, instance, store, *, now=None, for_start=False):
    now = now or datetime.now(CHINA)
    start = day_start(now)
    exe = Path(executable).resolve()
    latest_attempt = None
    attempts = []
    latest = None
    for path in Path(store).glob('*.json'):
        if not re.fullmatch('[0-9a-f]{32}', path.stem):
            continue
        try:
            record = m9a.read_saved_record(path)
            m9a._validate_record(record)
            if (record['request_id'] != path.stem or Path(record['executable']).resolve() != exe
                    or record['instance'] != instance):
                continue
            created = datetime.fromisoformat(record['created_at'])
            if not created.tzinfo or created > now:
                continue
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if for_start:
            if created < start or record['state'] == 'not_started':
                continue
            attempts.append((created, path.stem, record))
            continue
        if latest is None or (created, path.stem) > (latest[0], latest[1]['request_id']):
            latest = (created, record)
        if (created >= start and record['state'] != 'not_started'
                and (latest_attempt is None or (created, path.stem) >
                     (latest_attempt[0], latest_attempt[1]['request_id']))):
            latest_attempt = (created, record)

    if for_start:
        # 从最新记录开始回放，明确未执行的启动拒绝不能遮住更早的部分执行。
        for _, _, record in sorted(attempts, reverse=True):
            result = m9a.replay_result(record, store)
            if (result.get('session_evidence') or {}).get('started') is not False:
                return dict(day=start, today=result)
        return dict(day=start, today=None)
    today = m9a.replay_result(latest_attempt[1], store) if latest_attempt else None
    if latest:
        latest = today if latest_attempt == latest else m9a.replay_result(latest[1], store)
    return dict(day=start, latest=latest, today=today)
