import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
from temp_cleanup import FixtureDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from games import zzz_support as zzz, zzz_cli as cli, zzz_log


def line(msg, *, file='operation.py', time='12:00:01.100'):
    return f'[{time}] [{file} 451] [INFO]: {msg}\n'


def operation(name, msg):
    return line(f'指令[ {name} ] {msg}')


def prefix():
    return (line('OneDragon 集成启动器 v2.6.0', file='runtime_launcher.py')
            + line('指定运行实例: [1]', file='application_launcher.py')
            + operation(zzz_log.GROUP, '节点 获取应用组配置 返回状态 成功'))


def prefix_with_launcher(root, pid):
    marker = root / '.install' / 'git_fetch_tmp' / f'fetch_{pid}_55khdv_i'
    return prefix().replace(line('指定运行实例: [1]', file='application_launcher.py'),
                            line(zzz_log.FETCH_IMPORT + str(marker), file='git_service.py')
                            + line('指定运行实例: [1]', file='application_launcher.py'))


def finish(status='success'):
    if status == 'success':
        return (operation(zzz_log.GROUP, '执行成功 返回状态 全部结束')
                + operation('一条龙', '执行成功 返回状态 全部结束'))
    return operation('一条龙', '执行失败 返回状态 ' + ('人工结束' if status == 'stopped' else '游戏未就绪'))


def completed_apps(apps, *, failed=None, skipped=None):
    log = ''
    for app in apps:
        name = zzz_log.TASKS[app]
        if app == skipped:
            log += operation(zzz_log.GROUP, f'节点 执行应用 -> 执行应用 返回状态 应用已完成 {name}')
            continue
        outcome = '执行失败 返回状态 超时' if app == failed else '执行成功 返回状态 成功'
        log += operation(name, outcome)
        log += operation(zzz_log.GROUP, '节点 执行应用 -> 执行应用 返回状态 下一个')
    return log


def rows(raw):
    return [(match[2], match[3], [line]) for line in raw.splitlines()
            if (match := zzz_log.HEADER.fullmatch(line))]


def closed_unknown_record(root, *, pid=42064):
    start = datetime(2026, 11, 12, 12, 0).astimezone()
    return dict(request_id='a' * 32, state='unknown', tasks={}, session_ended=True,
                session_end_reason='原 CLI 已退出，未发现一条龙执行占用',
                command=[str(root / cli.EXE), *cli.ARGS], pid=pid,
                created_ticks=int((start - cli.EPOCH).total_seconds()) * 10_000_000,
                requested_at=(start - timedelta(seconds=1)).isoformat(), started_at=start.isoformat(),
                ended_at=(start + timedelta(seconds=3)).isoformat(), exit_code=0,
                game_close=dict(enabled=True, status='blocked', reason='当时未取得正常终态'))


class SummaryTests(unittest.TestCase):
    def test_direct_failure_overrides_group_success_and_nested_failure_does_not(self):
        enabled = ['email', 'city_fund']
        inner = operation('等待大世界画面', '执行失败 返回状态 未到达大世界')
        normal = prefix() + inner + completed_apps(enabled, skipped='email') + finish()
        self.assertEqual(zzz_log.daily_result(rows(normal), 'success', enabled), ('success', ''))
        abnormal = prefix() + inner + completed_apps(enabled, failed='city_fund', skipped='email') + finish()
        self.assertEqual(zzz_log.daily_result(rows(abnormal), 'success', enabled), ('failed', '丽都城募：超时'))
        ridu = prefix() + completed_apps(['ridu_weekly'], failed='ridu_weekly') + finish()
        self.assertEqual(zzz_log.daily_result(rows(ridu), 'success', ['ridu_weekly']), ('failed', '丽都周纪：超时'))
        self.assertEqual(zzz_log.daily_result(rows(abnormal.replace('超时', '人工结束')), 'success', enabled)[0],
                         'stopped')

    def test_signin_names_share_one_required_direct_application(self):
        enabled = ['daily_signin']
        old = completed_apps(enabled)
        new = old.replace('每日签到', '每日抽签')
        for body, expected in ((old, 'success'), (new, 'success'), (old + new, 'unknown'),
                               ('', 'unknown'), (new.replace('每日抽签', '未知应用'), 'unknown'),
                               (new.replace('每日抽签', '吼吼饼铺'), 'unknown'),
                               (new.replace('执行成功', '执行失败') + old, 'failed')):
            with self.subTest(body=body):
                events = rows(prefix() + body + finish())
                self.assertEqual(zzz_log.daily_result(events, 'success', enabled)[0], expected)
                if expected == 'success':
                    self.assertEqual(zzz_log.summarize(events, enabled)[1], {'每日签到': 'success'})

    def test_eight_flows_distinguish_group_success_failure_and_skipped(self):
        raw = prefix()
        for name in ('邮件', '每日签到', '录像店营业', '咖啡店', '体力刷本', '丽都周纪 (领奖励)'):
            raw += operation(name, '节点 检测游戏窗口 返回状态 成功')
            raw += operation(name, '执行成功 返回状态 ' + ('无需运行' if name == '咖啡店' else '成功'))
        raw += operation('等待大世界画面', '执行失败 返回状态 未到达大世界')
        raw += operation('活跃度奖励', '执行失败 返回状态 超时')
        raw += operation(zzz_log.GROUP, '节点 执行应用 返回状态 应用已完成 丽都城募')
        state, tasks, archived = zzz_log.summarize(rows(raw + finish()))
        self.assertEqual(state, 'success')
        self.assertEqual(len(tasks), 8)
        self.assertEqual(tasks['活跃度奖励'], 'failed')
        self.assertEqual(tasks['丽都城募'], 'skipped')
        self.assertEqual(tasks['咖啡店'], 'success')
        self.assertIn('未到达大世界', archived)
        self.assertNotIn('到账', zzz_log.format_tasks(tasks))

    def test_disabled_is_hidden_missing_is_unknown_and_duplicate_terminal_is_unknown(self):
        raw = prefix() + operation(zzz_log.GROUP, '节点 执行应用 返回状态 应用未启用 邮件')
        raw += operation('咖啡店', '执行成功 返回状态 无需运行') * 2
        _, tasks, _ = zzz_log.summarize(rows(raw + finish()), ['email', 'coffee', 'daily_signin'])
        self.assertEqual(tasks, {'每日签到': 'unknown', '咖啡店': 'unknown'})

    def test_partial_failure_stopped_and_conflicting_boundaries(self):
        raw = prefix() + operation('邮件', '节点 检测游戏窗口 返回状态 成功')
        self.assertEqual(zzz_log.summarize(rows(raw))[1], {'邮件': 'running'})
        for state in ('failed', 'stopped'):
            self.assertEqual(zzz_log.summarize(rows(raw + finish(state)))[:2], (state, {'邮件': 'unknown'}))
        for bad in (prefix(), line('GUI run', file='one_dragon_run_interface.py'),
                    line('开始加载实例配置 2', file='one_dragon_context.py')):
            with self.assertRaises(zzz.AdapterError):
                zzz_log.summarize(rows(raw + bad))
        self.assertEqual(zzz_log.summarize(rows(raw.replace('指定运行实例: [1]', '其他信息'))), (None, {}, ''))
        with self.assertRaises(zzz.AdapterError):
            zzz_log.summarize(rows(raw + operation('一条龙', '执行成功 返回状态 全部结束')))

    def test_rollover_filters_old_and_post_exit_lines(self):
        with FixtureDirectory() as tmp:
            folder = Path(tmp)
            active = folder / 'log.txt'
            (folder / 'log.txt.2026-11-06').write_text(line('older'), encoding='utf-8')
            active.write_text(line('old baseline'), encoding='utf-8')
            window = zzz_log.LogWindow(folder)
            with active.open('a', encoding='utf-8') as stream:
                stream.write(line('other before start', time='23:58:00.000'))
                stream.write(line('our update', time='23:59:00.000'))
            active.rename(folder / 'log.txt.2026-11-07')
            active.write_text(line('our finish', time='00:00:01.000')
                              + line('other after exit', time='00:01:00.000'), encoding='utf-8')
            instant = datetime(2026, 11, 8, 0, 1).timestamp()
            os.utime(active, (instant, instant))
            captured = window.read(datetime(2026, 11, 7, 23, 58, 59).astimezone(),
                                   datetime(2026, 11, 8, 0, 0, 2).astimezone())
            self.assertEqual([entry[1] for entry in captured], ['our update', 'our finish'])
            (folder / 'log.txt.2026-11-07').unlink()
            with self.assertRaisesRegex(zzz.AdapterError, '轮换丢失'):
                window.read(datetime.now().astimezone(), datetime.now().astimezone())

    def test_rewritten_anchor_is_rejected(self):
        with FixtureDirectory() as tmp:
            path = Path(tmp) / 'log.txt'
            path.write_bytes(b'old\n')
            window = zzz_log.LogWindow(path.parent)
            path.write_bytes(b'new\n')
            with self.assertRaisesRegex(zzz.AdapterError, '截断或重写'):
                window.read(datetime.now().astimezone(), datetime.now().astimezone())


class HistoryReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = FixtureDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root = base / 'upstream'
        self.folder = self.root / '.log'
        self.folder.mkdir(parents=True)
        self.http = base / 'zzz_http'
        self.record = closed_unknown_record(self.root)
        self.log = self.folder / 'log.txt.2026-11-12'
        self.raw = prefix_with_launcher(self.root, self.record['pid']) + completed_apps(zzz_log.TASKS) + finish()

    def test_only_saved_day_and_process_window_are_used_and_files_unchanged(self):
        daily = cli.Daily(self.http)
        path = cli.log_path(daily.store, self.record).with_suffix('.json')
        zzz._write(path, self.record)
        original = path.read_bytes()
        self.log.write_text(self.raw + prefix().replace('12:00:01.100', '12:05:00.100'), encoding='utf-8')
        old_log = self.folder / 'log.txt.2026-11-11'
        old_log.write_text(self.raw, encoding='utf-8')
        upstream = self.log.read_bytes()
        restored = cli.Daily(self.http)
        self.assertEqual(restored.record, self.record)
        replayed = restored.replay_for_display(restored.record)
        self.assertEqual(replayed['state'], 'success')
        self.assertEqual(replayed['tasks'], dict.fromkeys(zzz_log.TASKS.values(), 'success'))
        self.assertIn('fetch_42064_', replayed['log_tail'])
        self.assertEqual(next(cli.history(restored.store)), self.record)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.log.read_bytes(), upstream)
        self.assertFalse(cli.log_path(restored.store, self.record).exists())
        self.assertFalse(restored.protected)

    def test_explicit_review_requires_original_scope_and_matching_archive(self):
        import hashlib
        daily = cli.Daily(self.http)
        key = self.record['request_id']
        archive = cli.log_path(daily.store, self.record)
        record_path = archive.with_suffix('.json')
        zzz._write(record_path, self.record)
        with self.assertRaisesRegex(zzz.AdapterError, '缺少当次'):
            daily.review_archived_result(key)

        for events, expected in ((self.raw, 'success'),
                                 (self.raw.replace('每日签到', '每日抽签'), 'success'),
                                 (self.raw.replace('每日签到', '未知应用'), 'unknown'),
                                 (prefix_with_launcher(self.root, self.record['pid']) + finish(), 'unknown'),
                                 (self.raw.removesuffix(finish()) + completed_apps(['daily_signin']) + finish(), 'unknown'),
                                 (self.raw.replace('指令[ 每日签到 ] 执行成功', '指令[ 每日签到 ] 执行失败'), 'failed')):
            with self.subTest(expected=expected):
                raw = events.encode('utf-8')
                scope = dict(enabled=list(zzz_log.TASKS), fingerprint='a' * 64,
                             log_sha256=hashlib.sha256(raw).hexdigest())
                zzz._write(record_path, dict(self.record, result_scope=scope))
                archive.write_bytes(raw)
                original = record_path.read_bytes()
                if expected == 'unknown':
                    with self.assertRaises(zzz.AdapterError):
                        daily.review_archived_result(key)
                else:
                    self.assertEqual(daily.review_archived_result(key)[:2], (key, expected))
                self.assertEqual(record_path.read_bytes(), original)
                self.assertEqual(archive.read_bytes(), raw)
        archive.write_bytes(b'changed')
        with self.assertRaisesRegex(zzz.AdapterError, '不匹配'):
            daily.review_archived_result(key)

    def test_legacy_review_requires_every_registered_app_and_a_complete_group(self):
        daily = cli.Daily(self.http)
        key = self.record['request_id']
        archive = cli.log_path(daily.store, self.record)
        record_path = archive.with_suffix('.json')
        record = dict(self.record, upstream_state='success',
                      upstream_commit_after=zzz_log.LEGACY_SCOPE_COMMIT, error='默认应用组执行范围无法核实',
                      tasks=dict.fromkeys(zzz_log.TASKS.values(), 'unknown'))
        zzz._write(record_path, record)
        original = record_path.read_bytes()
        opening = prefix_with_launcher(self.root, record['pid']).replace(
            '获取应用组配置 返回状态 成功', zzz_log.LEGACY_GROUP_OPEN)
        first = operation(zzz_log.GROUP, '节点 获取应用组配置 -> 执行应用 返回状态 应用未启用 兑换码')
        disabled = [name for name, app in zzz_log.LEGACY_GROUP_APPS.items() if app not in zzz_log.TASKS]
        other_disabled = ''.join(operation(zzz_log.GROUP, '节点 ' + zzz_log.LEGACY_GROUP_STEP
                                           + '应用未启用 ' + name) for name in disabled if name != '兑换码')
        closing = (operation(zzz_log.GROUP, '节点 ' + zzz_log.LEGACY_GROUP_STEP + '全部结束')
                   + operation(zzz_log.GROUP, '节点 ' + zzz_log.LEGACY_GROUP_CLOSE) + finish())
        apps = ''.join(operation(name, '节点 检测游戏窗口 返回状态 成功') + completed_apps([app])
                       for app, name in zzz_log.TASKS.items())
        apps = apps.replace('每日签到', '每日抽签')
        raw = opening + first + apps + other_disabled + closing
        archive.write_text(raw, encoding='utf-8')
        self.assertEqual(daily.review_archived_result(key), (key, 'success', ''))

        nested_failure = operation('返回大世界', '执行失败 返回状态 超时')
        with_nested = raw.replace(operation('每日抽签', '执行成功 返回状态 成功'),
                                  nested_failure + operation('每日抽签', '执行成功 返回状态 成功'))
        archive.write_text(with_nested, encoding='utf-8')
        self.assertEqual(daily.review_archived_result(key), (key, 'success', ''))
        failed = raw.replace('指令[ 每日抽签 ] 执行成功', '指令[ 每日抽签 ] 执行失败')
        archive.write_text(failed, encoding='utf-8')
        self.assertEqual(daily.review_archived_result(key)[1], 'failed')

        for damaged in (
            raw.replace('未启用 兑换码', '未启用 未知应用'),
            raw.replace('未启用 兑换码', '未启用 迷失之地'),
            raw.replace(other_disabled, ''),
            raw.replace(operation('每日抽签', '执行成功 返回状态 成功'), ''),
            raw.replace(operation('每日抽签', '执行成功 返回状态 成功'), nested_failure),
            raw.removesuffix(closing),
            raw.rstrip(),
            opening + first + other_disabled + ''.join(
                operation(zzz_log.GROUP, '节点 ' + zzz_log.LEGACY_GROUP_STEP + '应用未启用 ' + name)
                for name in zzz_log.TASKS.values()) + closing,
        ):
            archive.write_text(damaged, encoding='utf-8')
            with self.assertRaises(zzz.AdapterError):
                daily.review_archived_result(key)
        self.assertEqual(record_path.read_bytes(), original)

    def test_missing_conflicting_or_unattributed_logs_remain_unknown(self):
        self.assertIsNone(cli.Daily(self.http).replay_for_display(self.record))
        for raw in (self.raw + prefix(), self.raw.replace('fetch_42064_', 'fetch_42065_'),
                    self.raw.replace('指定运行实例: [1]', '指定运行实例: [2]'),
                    self.raw.removesuffix(finish())):
            with self.subTest(raw=raw[:100]):
                self.log.write_text(raw, encoding='utf-8')
                self.assertIsNone(cli.Daily(self.http).replay_for_display(self.record))

    def test_unverified_exit_or_protected_request_is_not_replayed(self):
        self.log.write_text(self.raw, encoding='utf-8')
        daily = cli.Daily(self.http)
        for record in (dict(self.record, created_ticks=1), dict(self.record, exit_code=7),
                       dict(self.record, session_ended=False), dict(self.record, recovery={})):
            self.assertIsNone(cli.Daily(self.http).replay_for_display(record))
        zzz._write(cli.log_path(daily.store, self.record).with_suffix('.json'), self.record)
        zzz._exclusive(daily.lock, {'request_id': self.record['request_id']})
        protected = cli.Daily(self.http)
        self.assertIsNone(protected.replay_for_display(protected.record))
        self.assertTrue(protected.protected)


class DailyTests(unittest.TestCase):
    def setUp(self):
        temp = FixtureDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'upstream'
        self.folder = self.root / '.log'
        self.folder.mkdir(parents=True)
        self.exe = self.root / cli.EXE
        self.exe.touch()
        self.game = self.root / cli.GAME_EXE
        self.game.touch()
        self.target = dict(status='captured', path=str(self.game), pid=816, created='4567')
        config = self.root / 'config/01/one_dragon'
        config.mkdir(parents=True)
        (self.root / 'config/one_dragon.yml').write_bytes(b'instances')
        (config / '_group.yml').write_bytes(b'group')
        self.http = self.root.parent / 'http'
        self.daily = cli.Daily(self.http)
        self.addCleanup(self.daily.close)
        self.start_time = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).astimezone()
        self.process = Mock(pid=718, created=self.ticks(self.start_time))
        self.process.poll.return_value = None
        mocks = {
            'games.zzz_cli.launch_elevated': self.process,
            'games.zzz_support.system_snapshot': {'processes': [], 'listeners': []},
            'games.zzz_support.read_profile': dict(instance_run='全部实例', enabled=list(zzz_log.TASKS),
                                          fingerprint=hashlib.sha256(b'instancesgroup').hexdigest(),
                                          game_path=str(self.game), group_known=True),
            'games.zzz_support.upstream_commit': 'a' * 40,
            'games.game_window.check_target': self.target,
        }
        for target, value in mocks.items():
            fixture = patch(target, return_value=value)
            setattr(self, target.rsplit('.', 1)[1], fixture.start())
            self.addCleanup(fixture.stop)

    @staticmethod
    def ticks(stamp):
        return int((stamp - cli.EPOCH).total_seconds()) * 10_000_000

    def start(self, *, close_game=True):
        return self.daily.start(self.root, self.root/'python.exe', self.http, close_game=close_game)

    def observe_game(self):
        log = prefix() + operation('邮件', '节点 检测游戏窗口 返回状态 成功')
        with patch.object(self.daily.window, 'read', return_value=rows(log)):
            self.daily.poll()

    def complete(self, raw, code=0):
        path = self.folder / 'log.txt'
        with path.open('a', encoding='utf-8') as stream:
            stream.write(raw)
        self.process.poll.return_value = (code, self.process.created + 30_000_000)
        return self.daily.poll()

    def test_exact_elevated_process_and_terminal_are_both_required(self):
        record = self.start()
        self.launch_elevated.assert_called_once_with(self.exe)
        self.assertEqual(record['command'], [str(self.exe), '--onedragon', '--instance', '1'])
        self.assertEqual(record['pid'], self.process.pid)
        self.assertTrue(self.daily.protected)
        with self.assertRaises(FileExistsError):
            cli.Daily(self.http).start(self.root, self.root/'python.exe', self.http)
        self.assertEqual(self.daily.poll()['state'], 'starting')
        record = self.complete(prefix() + operation('邮件', '执行成功 返回状态 成功') + finish())
        self.assertTrue(record['session_ended'])
        self.assertEqual(record['state'], 'unknown')
        self.assertIn('执行范围', record['error'])
        self.assertEqual(record['tasks']['邮件'], 'success')
        self.assertEqual(record['tasks']['丽都周纪'], 'unknown')
        self.assertFalse(self.daily.protected)
        self.process.close.assert_called_once()
        self.assertIn('指令[ 邮件 ]', cli.log_path(self.daily.store, record).read_text(encoding='utf-8'))

    def test_startup_evidence_precedes_launch_and_update_only_exit(self):
        def launch(exe):
            saved = self.daily._protected_record()
            self.assertEqual(saved['startup_scope'], dict(instance=1, enabled=list(zzz_log.TASKS),
                fingerprint=hashlib.sha256(b'instancesgroup').hexdigest()))
            self.assertNotIn('pid', saved)
            return self.process

        self.launch_elevated.side_effect = launch
        self.start()
        raw = ''.join(prefix_with_launcher(self.root, self.process.pid).splitlines(True)[:2])
        raw += line('更新完成', file='runtime_launcher.py')
        record = self.complete(raw, 0xC000013A)
        path = cli.log_path(self.daily.store, record)
        self.assertEqual(path.read_text(encoding='utf-8'), raw)
        self.assertEqual(zzz._read(path.with_suffix('.json'))['startup_scope'], record['startup_scope'])
        self.assertEqual(record['state'], 'unknown')
        self.assertIn('更新完成，未确认日常开始', record['error'])
        self.assertNotIn('result_scope', record)
        self.assertIsNone(self.daily.replay_for_display(record))
        self.assertIn('仅有启动前范围', self.daily.archive_review_limit(record))
        self.check_target.assert_not_called()

    def test_unattributed_startup_is_not_archived(self):
        self.start()
        raw = ''.join(prefix_with_launcher(self.root, 999).splitlines(True)[:2])
        record = self.complete(raw)
        self.assertIn('无法关联', record['error'])
        self.assertFalse(cli.log_path(self.daily.store, record).exists())
        self.assertEqual(record['state'], 'unknown')

    def test_startup_write_failure_prevents_launch(self):
        with patch.object(self.daily, '_save', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(zzz.AdapterError, '无法保存启动范围'):
                self.start()
        self.launch_elevated.assert_not_called()
        self.assertIsNone(self.daily.record)
        self.assertFalse(self.daily.protected)

    def test_incomplete_group_keeps_only_preflight_scope(self):
        self.start()
        record = self.complete(prefix() + completed_apps(['email']))
        self.assertIn('缺少应用组终态', record['error'])
        self.assertEqual(record['state'], 'unknown')
        self.assertNotIn('result_scope', record)
        self.assertIn('执行中断', zzz_log.incomplete_reason(rows(prefix())))

    def test_exact_exit_without_terminal_releases_but_preserves_unknown(self):
        record = self.start()
        self.assertEqual(self.complete('', code=0)['state'], 'unknown')
        self.assertIn('startup_scope', record)
        self.assertNotIn('result_scope', record)
        self.assertTrue(record['session_ended'])
        self.assertFalse(self.daily.protected)
        restored = cli.Daily(self.http)
        self.assertEqual(restored.record['request_id'], record['request_id'])
        self.assertEqual(restored.record['state'], 'unknown')
        self.assertFalse(restored.protected)
        self.check_target.assert_not_called()

    def test_result_is_stored_per_request_without_daily_counters(self):
        self.read_profile.return_value['enabled'] = ['city_fund']
        record = self.start(close_game=False)
        self.complete(prefix() + completed_apps(['city_fund']) + finish())
        self.assertEqual(record['state'], 'success')
        self.assertEqual(record['tasks'], {'丽都城募': 'success'})
        self.assertNotIn('daily_evidence', record)
        self.assertNotIn('daily_scope', record)
        self.assertEqual(record['game_close']['status'], 'disabled')

    def test_mismatched_held_process_cannot_release(self):
        record = self.start()
        self.process.created += 1
        self.process.poll.return_value = (0, self.process.created + 30_000_000)
        self.daily.poll()
        self.assertTrue(self.daily.protected)
        self.assertEqual(record['state'], 'unknown')
        self.assertIn('身份与本次记录不匹配', record['session_wait'])
        self.process.poll.assert_not_called()
        self.check_target.assert_not_called()

    def test_untrusted_handoff_is_unknown_and_cancellation_does_not_hold_lock(self):
        self.launch_elevated.side_effect = cli.ElevationCancelled('cancelled')
        self.assertEqual(self.start()['state'], 'cancelled')
        self.assertFalse(self.daily.protected)
        self.launch_elevated.side_effect = zzz.AdapterError('no process handle')
        self.assertEqual(self.start()['state'], 'unknown')
        self.assertTrue(self.daily.protected)
        self.assertFalse(self.daily.can_recover)

    def test_http_service_protection_blocks_cli_and_is_preserved(self):
        lock = self.http/'service.lock'
        zzz._exclusive(lock, {'owner': 'old'})
        original = lock.read_bytes()
        with self.assertRaisesRegex(zzz.AdapterError, 'HTTP'):
            self.start()
        self.assertEqual(lock.read_bytes(), original)
        self.launch_elevated.assert_not_called()
        self.assertFalse(self.daily.protected)

    def test_unknown_listener_or_competing_process_blocks_attribution(self):
        self.system_snapshot.return_value['listeners'] = [{'pid': 900}]
        with self.assertRaisesRegex(zzz.AdapterError, '23001'):
            self.start()
        self.system_snapshot.return_value['listeners'] = []
        self.start()
        self.system_snapshot.return_value['processes'] = [{'pid': 900, 'name': cli.EXE}]
        self.daily.poll()
        self.system_snapshot.return_value['processes'] = []
        result = self.complete(prefix() + finish())
        self.assertEqual(result['state'], 'unknown')
        self.assertTrue(result['session_ended'])
        self.assertFalse(self.daily.protected)

    def test_matching_log_survives_unknown_launcher_but_close_remains_blocked(self):
        self.start()
        self.observe_game()
        self.system_snapshot.return_value['processes'] = [{'pid': 900, 'name': cli.EXE}]
        self.daily.poll()
        raw = prefix_with_launcher(self.root, self.process.pid) + completed_apps(zzz_log.TASKS) + finish()
        result = self.complete(raw)
        self.assertEqual(result['state'], 'success')
        self.assertEqual(result['tasks'], dict.fromkeys(zzz_log.TASKS.values(), 'success'))
        self.assertIn('900', result['occupancy_warning'])
        self.assertIn('仍在复核执行占用', result['session_wait'])
        self.assertTrue(self.daily.protected)
        self.assertEqual(result['game_close']['status'], 'blocked')
        self.assertIn('独占执行', result['game_close']['reason'])
        self.check_target.assert_called_once()  # 只记录游戏身份。
        self.system_snapshot.return_value['processes'] = []
        self.daily.poll()
        self.assertTrue(result['session_ended'])
        self.assertNotIn('session_wait', result)
        self.assertFalse(self.daily.protected)
        self.check_target.assert_called_once()
        self.assertEqual(next(cli.history(self.daily.store)), result)
        self.assertIn('fetch_718_', cli.log_path(self.daily.store, result).read_text(encoding='utf-8'))

    def version_query_rows(self):
        stamp = self.process.created + cli.DOTNET_FILETIME_OFFSET
        parent = dict(pid=self.process.pid, name=cli.EXE, path=str(self.exe),
                      created=str(stamp // 10 * 10))
        child = dict(parent, pid=900, parent=self.process.pid, created=str(stamp + 10000),
                     command=f'"{self.exe}" --version')
        return parent, child

    def test_version_query_permits_capture_but_waits_for_exit_before_close(self):
        self.start()
        parent, child = self.version_query_rows()
        snapshot = self.system_snapshot.return_value
        snapshot['processes'] = [parent, child]
        with patch.object(cli.time, 'time_ns', return_value=int(self.start_time.timestamp() + 2) * 10**9):
            self.observe_game()
        record = self.daily.record
        self.assertEqual(record['version_queries'][0]['pid'], child['pid'])
        self.assertEqual(record['game_close']['target'], self.target)
        snapshot['processes'] = [child]
        self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertTrue(self.daily.protected)
        self.assertEqual(record['game_close']['status'], 'waiting')
        self.check_target.assert_called_once()
        snapshot['processes'] = []
        self.check_target.return_value = dict(status='closed', reason='原游戏已退出')
        self.daily.poll()
        self.assertTrue(record['session_ended'])
        self.assertEqual(record['game_close']['status'], 'closed')
        self.check_target.assert_called_with(self.target['path'], cli.GAME_EXE,
                                            target=self.target, verify_window=True)

    def test_version_query_rejects_incomplete_or_conflicting_identity(self):
        self.start()
        parent, child = self.version_query_rows()
        for changes in (dict(command=None), dict(command=f'"{self.exe}" --version extra'),
                        dict(command='"other.exe" --version'), dict(parent=1),
                        dict(created=str(int(parent['created']) - 10)), dict(path=str(self.game))):
            with self.subTest(changes=changes):
                worker = dict(child, **changes)
                evidence = cli.LauncherOccupancy('occupied', [worker], [parent, worker])
                self.assertFalse(self.daily._verified_version_queries(evidence, None))
        for rows_seen in ([child], [dict(parent, created='0'), child]):
            evidence = cli.LauncherOccupancy('occupied', [child], rows_seen)
            self.assertFalse(self.daily._verified_version_queries(evidence, None))
        self.assertNotIn('version_queries', self.daily.record)

    def test_extra_launcher_before_game_capture_blocks_close_after_occupancy_clears(self):
        self.start()
        worker = dict(pid=42972, parent=800, created='1234', path=str(self.exe), name=cli.EXE,
                      command='not persisted')
        self.system_snapshot.return_value['processes'] = [worker]
        self.daily.poll()
        self.system_snapshot.return_value['processes'] = []
        raw = prefix_with_launcher(self.root, self.process.pid) + completed_apps(zzz_log.TASKS) + finish()
        result = self.complete(raw)
        self.assertTrue(result['session_ended'])
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['state'], 'success')
        self.assertEqual(result['game_close']['status'], 'blocked')
        self.assertNotIn('target', result['game_close'])
        self.assertEqual(result['occupancy_observation']['workers'],
                         [{key: worker[key] for key in ('pid', 'parent', 'created', 'path')}])
        self.check_target.assert_not_called()
        self.assertFalse(self.daily.protected)

    def test_matching_log_retains_failed_task_under_launcher_warning(self):
        self.start()
        self.system_snapshot.return_value['processes'] = [{'pid': 900, 'name': cli.EXE}]
        raw = prefix_with_launcher(self.root, self.process.pid) + completed_apps(zzz_log.TASKS, failed='email')
        result = self.complete(raw + finish('failed'))
        self.assertEqual(result['state'], 'failed')
        self.assertEqual(result['tasks']['邮件'], 'failed')
        self.assertTrue(self.daily.protected)
        self.check_target.assert_not_called()

    def test_foreign_pid_installation_or_second_run_does_not_restore_attribution(self):
        for prefix_log in (prefix_with_launcher(self.root, 900),
                           prefix_with_launcher(self.root.parent, self.process.pid),
                           prefix_with_launcher(self.root, self.process.pid) + prefix()):
            with self.subTest(prefix_log=prefix_log):
                self.process.poll.return_value = None
                self.start()
                self.system_snapshot.return_value['processes'] = [{'pid': 900, 'name': cli.EXE}]
                self.daily.poll()
                self.system_snapshot.return_value['processes'] = []
                result = self.complete(prefix_log + completed_apps(zzz_log.TASKS) + finish())
                self.assertEqual(result['state'], 'unknown')
                self.assertEqual(result['tasks'], {})
                self.assertFalse(self.daily.protected)
                self.assertFalse(cli.log_path(self.daily.store, result).exists())
        self.check_target.assert_not_called()

    def test_other_worker_or_listener_still_blocks_matching_log(self):
        for processes, listeners in (([{'pid': 901, 'name': 'python.exe'}], []),
                                     ([], [{'pid': 901}])):
            self.process.poll.return_value = None
            self.start()
            self.system_snapshot.return_value.update(processes=processes, listeners=listeners)
            result = self.complete(prefix_with_launcher(self.root, self.process.pid)
                                   + completed_apps(zzz_log.TASKS) + finish())
            self.assertEqual(result['state'], 'unknown')
            self.assertEqual(result['tasks'], {})
            self.assertTrue(self.daily.protected)
            self.system_snapshot.return_value.update(processes=[], listeners=[])
            self.daily.poll()
            self.assertFalse(self.daily.protected)
        self.check_target.assert_not_called()

    def test_f10_during_login_reports_stopped_while_cli_and_then_worker_remain(self):
        record = self.start()
        raw = (line('OneDragon 集成启动器 v2.6.1', file='runtime_launcher.py')
               + line('指定运行实例: [1]', file='application_launcher.py')
               + line('暂停运行', file='application_run_context.py')
               + operation('打开游戏', '执行失败 返回状态 人工结束') + finish('stopped'))
        with (self.folder/'log.txt').open('a', encoding='utf-8') as stream:
            stream.write(raw)
        with patch('games.zzz_cli.datetime', wraps=datetime) as clock:
            clock.now.return_value = self.start_time + timedelta(seconds=2)
            self.daily.poll()
        self.assertEqual(record['state'], 'stopped')
        self.assertIn('等待 CLI 进程退出', record['session_wait'])
        self.assertTrue(self.daily.protected)
        self.process.close.assert_not_called()
        self.system_snapshot.return_value['processes'] = [{'pid': 900, 'name': cli.EXE}]
        self.complete('', code=0)
        self.assertTrue(self.daily.protected)
        self.assertIn('CLI 已退出', record['session_wait'])
        self.assertIn('900', record['session_wait'])
        self.process.close.assert_not_called()
        self.system_snapshot.return_value['processes'] = []
        self.daily.poll()
        self.assertEqual(record['state'], 'stopped')
        self.assertTrue(record['session_ended'])
        self.assertFalse(self.daily.protected)
        self.assertEqual(record['game_close']['status'], 'blocked')
        self.check_target.assert_not_called()

    def test_recover_old_request_retains_evidence_and_never_closes_game(self):
        record = self.start()
        record.update(state='unknown', error='旧版检查报告身份未核验', exit_code=0,
                      requested_at=(self.start_time - timedelta(seconds=2)).isoformat(),
                      ended_at=cli._time(self.process.created + 30_000_000).isoformat())
        self.daily._save()
        self.daily.close()
        archived = cli.log_path(self.daily.store, record)
        archived.write_text('original log', encoding='utf-8')
        restored = cli.Daily(self.http)
        self.assertTrue(restored.can_recover)
        original = archived.with_suffix('.json').read_bytes()
        original_lock = restored.lock.read_bytes()
        with patch('games.zzz_cli.reopen_process', return_value=None) as observe:
            review = restored.review_recovery(self.root/'python.exe', record['request_id'])
            self.assertEqual(review['source'], 'saved_exit_record')
            self.assertTrue(restored.protected)
            recovered = restored.recover(self.root/'python.exe', review)
        self.assertEqual(observe.call_count, 2)
        observe.assert_called_with(self.process.pid, self.process.created, self.exe)
        self.assertFalse(restored.protected)
        self.assertTrue(recovered['session_ended'])
        self.assertTrue(recovered['recovery']['original_exit_verified'])
        self.assertFalse(recovered['queue_eligible'])
        self.assertEqual(recovered['state'], 'unknown')
        self.assertEqual(recovered['error'], record['error'])
        self.assertEqual(recovered['ended_at'], record['ended_at'])
        self.assertEqual(archived.read_text(encoding='utf-8'), 'original log')
        self.assertEqual(archived.with_suffix('.json').read_bytes(), original)
        self.assertEqual(cli._recovery_marker(restored.store, record['request_id']).read_bytes(), original_lock)
        self.assertEqual(next(cli.history(restored.store)), recovered)
        self.check_target.assert_not_called()

    def test_recover_rejects_live_unverified_or_occupied_request_without_writes(self):
        record = self.start()
        self.daily.close()
        restored = cli.Daily(self.http)
        saved = cli.log_path(restored.store, record).with_suffix('.json')
        previous = saved.read_bytes()
        for process, error, message in ((self.process, None, '仍在运行'),
                                        (None, PermissionError('拒绝访问'), '拒绝访问'),
                                        (None, zzz.AdapterError('PID 不匹配'), 'PID 不匹配')):
            with self.subTest(message=message), patch('games.zzz_cli.reopen_process', return_value=process, side_effect=error):
                with self.assertRaisesRegex((OSError, zzz.AdapterError), message):
                    restored.review_recovery(self.root/'python.exe', record['request_id'])
                self.assertTrue(restored.protected)
                self.assertEqual(saved.read_bytes(), previous)
        self.system_snapshot.return_value['listeners'] = [{'pid': 900}]
        with patch('games.zzz_cli.reopen_process', return_value=None), self.assertRaisesRegex(zzz.AdapterError, '23001'):
            restored.review_recovery(self.root/'python.exe', record['request_id'])
        self.assertTrue(restored.protected)
        self.assertEqual(saved.read_bytes(), previous)
        self.check_target.assert_not_called()

    def test_legacy_pid_absent_without_identity_needs_explicit_manual_receipt(self):
        record = self.start()
        del record['created_ticks']
        record['state'] = 'stopped'
        self.daily._save()
        self.daily.close()
        restored = cli.Daily(self.http)
        with patch('games.zzz_cli.reopen_process', return_value=None) as probe:
            review = restored.review_recovery(self.root/'python.exe', record['request_id'])
            probe.assert_called_once_with(self.process.pid, None, self.exe)
            self.assertEqual(review['source'], 'manual_occupancy_check')
            self.assertTrue(restored.protected)
            self.assertFalse((restored.store/'recoveries').exists())
            recovered = restored.recover(self.root/'python.exe', review)
        self.assertEqual(recovered['state'], 'stopped')
        self.assertTrue(recovered['recovery']['confirmed_by_user'])
        self.assertFalse(recovered['recovery']['original_exit_verified'])
        self.assertFalse(recovered['queue_eligible'])
        self.assertNotIn('exit_code', recovered)
        self.assertFalse(restored.protected)
        self.check_target.assert_not_called()

    def test_recovery_rechecks_occupancy_after_user_confirms(self):
        record = self.start()
        self.daily.close()
        restored = cli.Daily(self.http)
        with patch('games.zzz_cli.reopen_process', return_value=None):
            review = restored.review_recovery(self.root/'python.exe', record['request_id'])
            self.system_snapshot.return_value['processes'] = [dict(pid=333, parent=self.process.pid,
                name='worker.exe', path='C:/upstream/worker.exe', command='worker.exe')]
            with self.assertRaisesRegex(zzz.AdapterError, 'worker.exe PID 333'):
                restored.recover(self.root/'python.exe', review)
        self.system_snapshot.assert_called_with(parent_pid=self.process.pid)
        self.assertTrue(restored.protected)
        self.assertFalse((restored.store/'recoveries').exists())
        self.check_target.assert_not_called()

    def test_moved_setting_does_not_replace_original_worker_evidence(self):
        original = self.root.parent / 'external/python.exe'
        record = self.daily.start(self.root, original, self.http)
        self.daily.close()
        moved = self.root.parent / 'new/env/python.exe'
        self.system_snapshot.return_value['processes'] = [dict(pid=14, name='python.exe',
            path=record['worker_image'], command='python background.py')]
        restored = cli.Daily(self.http)
        with patch('games.zzz_cli.reopen_process', return_value=None):
            with self.assertRaisesRegex(zzz.AdapterError, 'PID 14'):
                restored.review_recovery(moved, record['request_id'], configured_root=moved.parent)
            del record['worker_image']
            self.daily._save()
            self.system_snapshot.return_value['processes'] = []
            with self.assertRaisesRegex(zzz.AdapterError, '原设置'):
                restored.review_recovery(moved, record['request_id'], configured_root=moved.parent)
            review = restored.review_recovery(original, record['request_id'], configured_root=self.root)
            with self.assertRaisesRegex(zzz.AdapterError, '证据变化'):
                restored.recover(moved, review, configured_root=self.root)
            self.assertTrue(restored.protected)

    def test_success_log_cannot_override_abnormal_process_exit(self):
        self.start()
        record = self.complete(prefix() + finish(), code=1)
        self.assertEqual(record['state'], 'unknown')
        self.assertTrue(record['session_ended'])
        self.assertFalse(self.daily.protected)

    def test_failure_stop_and_multiple_archives(self):
        paths = []
        for state in ('failed', 'stopped'):
            self.process.poll.return_value = None
            self.start()
            result = self.complete(prefix() + finish(state))
            self.assertEqual(result['state'], state)
            self.assertFalse(self.daily.protected)
            paths.append(cli.log_path(self.daily.store, result))
        self.assertEqual(len(set(paths)), 2)
        self.assertTrue(all(p.is_file() for p in paths))
        self.assertEqual({r['state'] for r in cli.history(self.daily.store)}, {'failed', 'stopped'})

    def test_close_after_eight_direct_successes_and_keep_result_in_history(self):
        def check(path, exe, *, target=None, verify_window=False):
            self.assertEqual(path, str(self.game))
            self.assertEqual(exe, cli.GAME_EXE)
            if target is None:
                return self.target
            self.assertEqual(target, self.target)
            self.assertTrue(verify_window)
            self.assertTrue(self.daily.protected)
            saved = next(cli.history(self.daily.store))
            self.assertEqual(saved['game_close']['status'], 'closing')
            return dict(status='closed', reason='退出确认')

        self.check_target.side_effect = check
        self.start()
        self.observe_game()
        self.check_target.assert_called_once()
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertEqual(record['state'], 'success')
        self.assertEqual(record['game_close']['status'], 'closed')
        self.assertFalse(self.daily.protected)
        self.assertEqual(next(cli.history(self.daily.store)), record)
        self.daily.poll()
        self.assertEqual(self.check_target.call_count, 2)

    def test_switch_off_never_captures_or_closes_game(self):
        self.start(close_game=False)
        self.observe_game()
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertEqual(record['game_close'], dict(enabled=False, status='disabled'))
        self.assertEqual(record['state'], 'success')
        self.check_target.assert_not_called()

    def test_disabled_and_normal_already_completed_do_not_block(self):
        enabled = ['email']
        self.read_profile.return_value['enabled'] = enabled
        self.check_target.side_effect = [self.target, dict(status='closed')]
        self.start()
        self.observe_game()
        disabled = operation(zzz_log.GROUP, '节点 执行应用 -> 执行应用 返回状态 应用未启用 咖啡店')
        record = self.complete(prefix() + disabled + completed_apps(enabled) + finish())
        self.assertEqual(record['tasks'], {'邮件': 'success'})
        self.assertEqual(record['game_close']['status'], 'closed')

        self.check_target.side_effect = [self.target, dict(status='closed')]
        self.check_target.reset_mock()
        self.process.poll.return_value = None
        self.start()
        self.observe_game()
        record = self.complete(prefix() + completed_apps(enabled, skipped='email') + finish())
        self.assertEqual(record['tasks'], {'邮件': 'skipped'})
        self.assertEqual(record['game_close']['status'], 'closed')
        self.assertEqual(self.check_target.call_count, 2)

    def test_all_skipped_can_capture_live_game_and_close_without_rewriting_history(self):
        enabled = ['email', 'ridu_weekly', 'city_fund']
        self.read_profile.return_value.update(enabled=enabled, app_ids=[*enabled, 'engagement_reward'])
        first = self.start(close_game=False)
        self.complete(prefix() + completed_apps(enabled) + finish())
        first_path = cli.log_path(self.daily.store, first).with_suffix('.json')
        original = first_path.read_bytes()
        self.process.created += 10 * 10_000_000
        self.process.poll.return_value = None
        self.start()
        skipped = ''.join(completed_apps([app], skipped=app) for app in enabled)
        disabled = operation(zzz_log.GROUP, '节点 执行应用 -> 执行应用 返回状态 应用未启用 活跃度奖励')
        raw = prefix() + disabled + skipped + finish()
        with patch.object(self.daily.window, 'read', return_value=rows(prefix())):
            self.daily.poll()
        self.assertEqual(self.daily.record['game_close']['target'], self.target)
        self.check_target.return_value = dict(status='closed')
        with patch.object(self.daily.window, 'read', return_value=rows(raw)):
            record = self.complete('')
        self.assertEqual(record['tasks'], dict.fromkeys(('邮件', '丽都周纪', '丽都城募'), 'skipped'))
        self.assertNotIn('ridu_claim', record)
        self.assertEqual(record['game_close']['status'], 'closed')
        self.check_target.assert_called_with(self.target['path'], cli.GAME_EXE, target=self.target, verify_window=True)
        self.assertEqual(first_path.read_bytes(), original)

    def test_ridu_exemption_never_closes_while_cli_or_direct_worker_is_alive(self):
        self.start()
        self.observe_game()
        # 与配置顺序一致，但周纪只留下可归因的节点和组推进。
        enabled = self.read_profile.return_value['enabled']
        raw = prefix() + completed_apps(enabled[:-2])
        raw += operation('丽都周纪 (领奖励)', '节点 领取积分 返回状态 找不到 100')
        raw += operation(zzz_log.GROUP, '节点 执行应用 -> 执行应用 返回状态 下一个')
        raw += completed_apps(['city_fund']) + finish()
        with patch.object(self.daily.window, 'read', return_value=rows(raw)):
            self.assertEqual(self.daily.poll()['game_close']['status'], 'waiting')
            self.system_snapshot.return_value['processes'] = [dict(
                pid=900, parent=self.process.pid, name='worker.exe', path='C:/helper/worker.exe', command='worker.exe')]
            self.assertEqual(self.complete('')['game_close']['status'], 'blocked')
        self.system_snapshot.assert_called_with(parent_pid=self.process.pid)
        self.check_target.assert_called_once()
        self.assertTrue(self.daily.protected)

    def test_skipped_task_still_requires_exclusive_execution_and_stable_group_config(self):
        enabled = ['daily_signin']
        profile = self.read_profile.return_value
        profile.update(enabled=enabled, app_ids=enabled, task_keys={'daily_signin': 'hou_hou_bakery'})
        fingerprint = profile['fingerprint']
        self.start(close_game=False)
        signin = (operation('每日签到', '节点 识别签到类型 返回状态 吼吼饼铺')
                  + operation('吼吼饼铺', '执行成功 返回状态 成功'))
        self.complete(prefix() + signin + completed_apps(enabled) + finish())
        raw = prefix() + completed_apps(enabled, skipped='daily_signin') + finish()

        for blocker in ('occupation', 'settings'):
            with self.subTest(blocker=blocker):
                self.process.created += 10 * 10_000_000
                self.process.poll.return_value = None
                self.system_snapshot.return_value['processes'] = []
                profile['fingerprint'] = fingerprint
                self.check_target.reset_mock()
                self.start()
                with patch.object(self.daily.window, 'read', return_value=rows(prefix())):
                    self.daily.poll()
                if blocker == 'occupation':
                    # 终态前身份仍可关联，但关闭前的二次占用检查会拒绝。
                    with patch.object(self.daily, '_check_exclusive',
                                      side_effect=[None, zzz.AdapterError('存在执行占用')]):
                        with patch.object(self.daily.window, 'read', return_value=rows(raw)):
                            record = self.complete('')
                    self.assertIn('执行占用', record['game_close']['reason'])
                    self.assertTrue(self.daily.protected)
                    with patch.object(self.daily.window, 'read', return_value=rows(raw)):
                        self.daily.poll()
                else:
                    profile['fingerprint'] = 'changed'
                    with patch.object(self.daily.window, 'read', return_value=rows(raw)):
                        record = self.complete('')
                    self.assertIn('配置已变化', record['game_close']['reason'])
                self.check_target.assert_called_once()

    def test_group_success_with_failed_task_or_unmatched_group_progress_preserves_game(self):
        for log, expected in ((completed_apps(zzz_log.TASKS, failed='email'), 'failed'),
                              (completed_apps(zzz_log.TASKS).replace('返回状态 下一个', '返回状态 进度未知', 1), 'unknown')):
            self.check_target.reset_mock()
            self.process.poll.return_value = None
            self.start()
            self.observe_game()
            record = self.complete(prefix() + log + finish())
            self.assertEqual(record['state'], expected)
            self.assertEqual(record['game_close']['status'], 'blocked')
            self.check_target.assert_called_once()

    def test_unresolved_pause_and_unsupported_enabled_app_keep_game(self):
        self.start()
        self.observe_game()
        paused = line('暂停运行', file='application_run_context.py')
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + paused + finish())
        self.assertIn('暂停', record['error'])
        self.check_target.assert_called_once()

        self.check_target.reset_mock()
        self.process.poll.return_value = None
        self.read_profile.return_value['enabled'] = [*zzz_log.TASKS, 'unknown_app']
        self.start()
        self.observe_game()
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertIn('执行范围无法核实', record['error'])
        self.check_target.assert_called_once()

    def test_no_close_on_stop_missing_log_or_unknown_process(self):
        self.start()
        self.observe_game()
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish('stopped'))
        self.assertEqual(record['state'], 'stopped')
        self.assertEqual(record['game_close']['status'], 'blocked')
        self.check_target.assert_called_once()

        self.check_target.reset_mock()
        self.process.poll.return_value = None
        self.start()
        with patch.object(self.process, 'poll', side_effect=OSError('身份读取失败')):
            self.assertEqual(self.daily.poll()['game_close']['status'], 'blocked')
            self.assertTrue(self.daily.protected)
        record = self.complete('')
        self.assertEqual(record['state'], 'unknown')
        self.assertFalse(self.daily.protected)
        self.check_target.assert_not_called()

    def test_game_identity_must_be_captured_before_exit_and_config_must_match(self):
        self.start()
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertIn('运行期间未确认游戏进程身份', record['game_close']['reason'])
        self.check_target.assert_not_called()

        self.process.poll.return_value = None
        self.start()
        self.observe_game()
        self.read_profile.return_value = dict(self.read_profile.return_value, game_path=str(self.game.with_name('other.exe')))
        record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertEqual(record['game_close']['status'], 'blocked')
        self.assertIn('游戏路径已变化', record['game_close']['reason'])
        self.check_target.assert_called_once()

    def test_other_occupancy_on_final_recheck_keeps_game(self):
        self.start()
        self.observe_game()
        with patch.object(self.daily, '_check_exclusive', side_effect=[None, zzz.AdapterError('存在执行占用')]):
            record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
        self.assertEqual(record['game_close']['reason'], '存在执行占用')
        self.assertTrue(self.daily.protected)
        self.check_target.assert_called_once()

    def test_close_failure_or_timeout_is_separate_and_not_retried(self):
        for outcome in (dict(status='blocked', reason='窗口归属不匹配'),
                        dict(status='unknown', reason='等待退出超时')):
            self.check_target.reset_mock()
            self.check_target.side_effect = [self.target, outcome]
            self.process.poll.return_value = None
            self.start()
            self.observe_game()
            record = self.complete(prefix() + completed_apps(zzz_log.TASKS) + finish())
            self.daily.poll()
            self.assertEqual(record['state'], 'success')
            self.assertEqual(record['game_close']['status'], outcome['status'])
            self.assertEqual(self.check_target.call_count, 2)


@unittest.skipUnless(os.name == 'nt', 'Windows ShellExecuteExW')
class ShellTests(unittest.TestCase):
    def test_runas_explicit_arguments_and_returned_handle_without_parent_pid_guess(self):
        exe = Path('C:/with spaces') / cli.EXE
        shell = Mock()
        ole = Mock()
        ole.CoInitializeEx.return_value = 0
        def execute(pointer):
            info = ctypes.cast(pointer, ctypes.POINTER(cli.ShellExecuteInfo)).contents
            self.assertEqual(info.lpVerb, 'runas')
            self.assertEqual(info.lpFile, str(exe))
            self.assertEqual(info.lpDirectory, str(exe.parent))
            self.assertEqual(info.lpParameters, '--onedragon --instance 1')
            self.assertTrue(info.fMask & 0x40)
            info.hProcess = 17
            return True
        shell.ShellExecuteExW.side_effect = execute
        kernel = Mock()
        with patch.object(ctypes, 'WinDLL', side_effect=[ole, shell, kernel]), patch.object(cli, 'ElevatedProcess') as tracked:
            self.assertIs(cli.launch_elevated(exe), tracked.return_value)
        tracked.assert_called_once_with(kernel, 17, exe)
        ole.CoUninitialize.assert_called_once()

    def test_handle_checks_image_and_distinguishes_exit_from_still_active_code(self):
        kernel = Mock()
        kernel.GetProcessId.return_value = 718
        exe = Path('C:/upstream') / cli.EXE
        def times(handle, created, exited, *_):
            ctypes.cast(created, ctypes.POINTER(wintypes.FILETIME)).contents.dwLowDateTime = 10
            ctypes.cast(exited, ctypes.POINTER(wintypes.FILETIME)).contents.dwLowDateTime = 20
            return True
        def image(handle, flags, buffer, size):
            buffer.value = str(exe.resolve())
            return True
        def exit_code(handle, code):
            ctypes.cast(code, ctypes.POINTER(wintypes.DWORD)).contents.value = 259
            return True
        kernel.GetProcessTimes.side_effect = times
        kernel.QueryFullProcessImageNameW.side_effect = image
        kernel.GetExitCodeProcess.side_effect = exit_code
        proc = cli.ElevatedProcess(kernel, 17, exe.resolve())
        kernel.WaitForSingleObject.return_value = 258
        self.assertIsNone(proc.poll())
        kernel.WaitForSingleObject.return_value = 0
        self.assertEqual(proc.poll(), (259, 20))
        proc.close()
        kernel.CloseHandle.assert_called_once_with(17)
        with self.assertRaisesRegex(zzz.AdapterError, '无法确认'):
            cli.ElevatedProcess(kernel, 18, exe.with_name('other.exe').resolve())

    def test_reopen_checks_reused_pid_and_distinguishes_missing_from_denied(self):
        kernel = Mock()
        path = Path('C:/upstream') / cli.EXE
        with patch.object(ctypes, 'WinDLL', return_value=kernel), patch.object(cli, 'ElevatedProcess') as tracked:
            kernel.OpenProcess.return_value = 17
            tracked.return_value.pid, tracked.return_value.created = 718, 999
            tracked.return_value.poll.return_value = None
            tracked.return_value.image.return_value = path
            with self.assertRaisesRegex(zzz.AdapterError, '当前是一条龙进程'):
                cli.reopen_process(718, 10, path)
            tracked.return_value.close.assert_called_once()
            kernel.OpenProcess.assert_called_once_with(0x101000, False, 718)
            tracked.return_value.image.side_effect = PermissionError('unknown image')
            with self.assertRaises(PermissionError):
                cli.reopen_process(718, 10, path)
            tracked.return_value.image.side_effect = None
            tracked.return_value.image.return_value = Path('C:/Windows/notepad.exe')
            self.assertIsNone(cli.reopen_process(718, 10, path))
            tracked.return_value.created = 10
            with self.assertRaisesRegex(zzz.AdapterError, '映像与旧记录不匹配'):
                cli.reopen_process(718, 10, path)
            tracked.return_value.image.return_value = path
            self.assertIs(cli.reopen_process(718, 10, path), tracked.return_value)
            kernel.OpenProcess.return_value = None
            with patch.object(ctypes, 'get_last_error', return_value=87):
                self.assertIsNone(cli.reopen_process(718, 10, path))
            with patch.object(ctypes, 'get_last_error', return_value=5), self.assertRaises(OSError):
                cli.reopen_process(718, 10, path)

    def test_exited_retained_object_uses_matching_creation_time_without_live_image(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 17
        kernel.GetProcessId.return_value = 64584
        kernel.WaitForSingleObject.return_value = 0
        kernel.GetExitCodeProcess.return_value = True
        kernel.QueryFullProcessImageNameW.return_value = False
        created, ended = 134388632852634765, 134388632991971146
        def times(handle, start, end, *_):
            for pointer, ticks in ((start, created), (end, ended)):
                value = ctypes.cast(pointer, ctypes.POINTER(wintypes.FILETIME)).contents
                value.dwLowDateTime, value.dwHighDateTime = ticks & 0xffffffff, ticks >> 32
            return True
        kernel.GetProcessTimes.side_effect = times
        with patch.object(ctypes, 'WinDLL', return_value=kernel):
            process = cli.reopen_process(64584, created, Path('C:/upstream')/cli.EXE)
        self.assertEqual(process.poll(), (0, ended))
        kernel.QueryFullProcessImageNameW.assert_not_called()
        process.close()
