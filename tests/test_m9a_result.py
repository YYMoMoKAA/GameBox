from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest

from games import m9a_result

NAMES = dict(StartUp="启动游戏", Wilderness="收取荒原", Psychube="每日心相",
             Combat="常规作战", CombatActivity="活动代币刷取", Bank="银行购物", Awards="领取奖励")


class DailyResultTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Path(folder.name)
        self.exe = self.store / 'm9a.exe'
        self.now = '2026-11-14T15:00:00+08:00'

    def add_run(self, hour, entries, *, account='123456789', terminal='SUCCEEDED',
                failure=None, skip=None, complete=True,
                instance='default', start_day=14, wrap_hour=None, conflicted=False):
        created = f'2026-11-{start_day:02}T{hour:02}:00:00+08:00'
        key = f'{len(list(self.store.glob("*.json"))) + 1:032x}'
        tasks = [NAMES[entry] for entry in entries]
        record = dict(request_id=key, executable=str(self.exe), instance=instance, tasks=tasks,
                      process='入口进程已退出', exit_code=0, pid=101, state='unknown', created_at=created,
                      selected_task_items=[dict(name=name, entry=entry) for name, entry in zip(tasks, entries)],
                      command=[str(self.exe), '--instance', instance, '--autostart', '--quit-after-run'])
        stamp = f'[2026-11-{start_day:02} {hour:02}:00:01.000][INF] '
        scope = f'[inst=配置 1/{instance}]'
        worker = stamp + scope + '[src=Worker][op=ExecuteTaskQueue] '
        monitor = stamp + scope + '[src=Monitor][op=MonitorLog] '
        lines = [stamp + '程序版本：v2.16.6-beta.1',
                 stamp + f'启动参数：内容=[[instance, {instance}], [autostart, ], [quit-after-run, ]]',
                 stamp + scope + '[src=UI][op=StartTask] 用户操作：启动任务 | resource=官服, fixture',
                 worker + f'准备执行任务队列：任务数量={len(tasks)}']
        lines += [worker + f'[任务管线合并] 任务#{n} 名称=[{name}] 入口=[{entry}] 参数=['
                  for n, (name, entry) in enumerate(zip(tasks, entries), 1)]
        lines.append(worker + '>>> 任务 启动任务开始（异步）。')
        if account:
            lines.append(monitor + f'[Record] 欢迎：司辰 - {account}')
        if conflicted:
            lines.append(monitor + '[Record] 欢迎：司辰 - 987654321')
        for name, entry in zip(tasks, entries):
            lines += [monitor + '开始任务：' + name, worker + '>>> 任务 队列任务开始（异步）。']
            if not complete:
                break
            if entry == skip:
                lines.append(monitor + '[Record] 当前不在活动时间内，跳过当前任务')
            elif entry in ('Combat', 'CombatActivity'):
                lines += [monitor + '[Record] ' + line for line in (
                    '目标刷图次数：8', '达到目标次数，准备结束任务', '任务结束，总共刷了 8 次')]
            lines.append(worker + '>>> 任务 队列任务完成（异步）。')
            if entry == failure:
                lines.append(monitor + '任务失败：' + name)
        if complete:
            lines.append(worker + '>>> 任务 启动任务完成（异步）。')
        if wrap_hour is not None:
            stamp = f'[2026-11-{start_day:02} {wrap_hour:02}:00:01.000][INF] '
        lines += [stamp + scope + f'[src=Worker][op=StopTask] 停止前状态：{terminal}', stamp + '应用已关闭']
        path = self.store / f'{key}.json'
        path.write_text(json.dumps(record), encoding='utf-8')
        path.with_suffix('.log').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return path

    def today(self, now=None):
        return m9a_result.read_today(self.exe, 'default', self.store, now=datetime.fromisoformat(now or self.now))

    def test_latest_failure_and_stop_win_and_history_stays_read_only(self):
        first = self.add_run(7, ['Psychube'])
        history = json.loads(first.read_text(encoding='utf-8'))
        history['task_summary'] = [dict(name='每日心相', detail='历史摘要')]
        first.write_text(json.dumps(history), encoding='utf-8')
        self.add_run(8, ['CombatActivity'], skip='CombatActivity')
        self.assertEqual(self.today()['today']['upstream_outcome'], 'succeeded')
        self.add_run(9, ['Combat'], failure='Combat')
        today = self.today()['today']
        self.assertEqual(today['upstream_outcome'], 'failed')
        self.assertIn('常规作战', today['session_evidence']['reason'])
        self.add_run(10, ['Psychube'], terminal='STOPPED', complete=False)
        before = {p: p.read_bytes() for p in self.store.iterdir()}
        self.assertEqual(self.today()['today']['upstream_outcome'], 'stopped')
        older = next(r for r in m9a_result.m9a.read_history(self.store) if r['request_id'] == first.stem)
        self.assertEqual(older['task_summary'], history['task_summary'])
        self.assertEqual({p: p.read_bytes() for p in self.store.iterdir()}, before)

    def test_repeat_preserves_partial_failure_and_ignores_other_instance(self):
        from types import SimpleNamespace
        from ui.repeat import previous

        path = self.add_run(9, ['Awards'], failure='Awards', terminal='NOT_STARTED')
        self.add_run(10, ['Awards'], instance='other')
        later = self.add_run(11, ['Awards'])
        later.write_text(json.dumps(dict(json.loads(later.read_bytes()), state='not_started')))
        session = SimpleNamespace(store=self.store)
        config = dict(executable=self.exe, instance='default')
        run = previous('1999', session, config, now=datetime.fromisoformat(self.now))
        self.assertEqual((run.key, run.state, run.risk), (path.stem, 'unknown', True))
        self.assertIn('领取奖励失败', run.reason)
        reset = datetime.fromisoformat('2026-11-15T05:00:00+08:00')
        self.assertFalse(previous('1999', session, config, now=reset).risk)

    def test_game_day_reset_and_instance_filter(self):
        self.add_run(4, ['Awards'])
        self.assertEqual(self.today('2026-11-14T04:59:00+08:00')['today']['upstream_outcome'], 'succeeded')
        self.assertIsNone(self.today('2026-11-13T21:00:00+00:00')['today'])
        self.add_run(9, ['Combat'], instance='other')
        self.assertIsNone(self.today()['today'])
        log = self.add_run(10, ['Awards']).with_suffix('.log')
        log.unlink()
        self.assertEqual(self.today()['today']['upstream_outcome'], 'unknown')

    def test_november_21_new_version_capture_replays_latest_and_today(self):
        entries = ('StartUp', 'Wilderness', 'Psychube', 'CombatActivity', 'Bank', 'Awards')
        path = self.add_run(21, entries, start_day=21)
        record = json.loads(path.read_text(encoding='utf-8'))
        record['upstream_outcome'] = 'unknown'
        record['tasks'][2] = '每日心相（意志解析）'
        record['selected_task_items'][2]['name'] = record['tasks'][2]
        path.write_text(json.dumps(record), encoding='utf-8')
        # Synthetic six-task queue with an activity skip.
        captured = (Path(__file__).parent / 'fixtures/m9a_synthetic.txt').read_text(encoding='utf-8')
        log = path.with_suffix('.log')
        log.write_text(captured, encoding='utf-8')
        before = (path.read_bytes(), log.read_bytes())
        result = self.today('2026-11-21T22:00:00+08:00')
        self.assertEqual(result['latest']['upstream_outcome'], 'succeeded')
        self.assertEqual((path.read_bytes(), log.read_bytes()), before)

        for variant in (captured.replace('v2.16.6-beta.1', '2027.1 (nightly)'),
                        ''.join(line for line in captured.splitlines(keepends=True) if '程序版本：' not in line)):
            log.write_text(variant, encoding='utf-8')
            replay = self.today('2026-11-21T22:00:00+08:00')
            self.assertEqual(replay['latest']['upstream_outcome'], 'succeeded')

        # Use an incomplete prefix of the same capture to verify conservative replay.
        partial = captured.splitlines(keepends=True)
        end = next(i for i, line in enumerate(partial) if '开始任务：领取奖励' in line)
        log.write_text(''.join(partial[:end + 1]), encoding='utf-8')
        result = self.today('2026-11-21T22:00:00+08:00')
        self.assertEqual(result['latest']['upstream_outcome'], 'unknown')
