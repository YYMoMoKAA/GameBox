"""Synthetic callbacks and temporary installation; never launch an upstream process."""
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from games import endfield_location, maaend, zzz_cli


STAMP = datetime(2026, 11, 24, 19, 31, 42)
TASK = 'DijiangRewards'


def callback(state, *, pid=55, reason=None, scope='owned'):
    detail = json.dumps(dict(entry=TASK, task_id=200000001, uuid=scope, reason=reason))
    return f'[{STAMP}][INF][Px{pid}][Tx2] [msg=Tasker.Task.{state}] [details={detail}]'


class MaaEndTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.exe = self.root/'MaaEnd.exe'
        self.launcher = self.root/'Launcher.exe'
        self.game = self.root/'games/Endfield Game/Endfield.exe'
        self.game.parent.mkdir(parents=True)
        for path in (self.exe, self.launcher, self.game):
            path.touch()
        (self.root/'interface.json').write_text('{"name":"MaaEnd","interface_version":2}', encoding='utf-8')
        self.config_path = self.root/maaend.CONFIG
        self.config_path.parent.mkdir()
        self.config = dict(lastActiveInstanceId='daily', settings=dict(hotkeys=dict(stopTasks='F11')),
                           instances=[dict(id='daily', name='快速日常', controllerName='Win32-Front',
                                           tasks=[dict(taskName=TASK, enabled=True)])])
        self.save_config()

    def save_config(self):
        self.config_path.write_text(json.dumps(self.config, ensure_ascii=False), encoding='utf-8')

    def test_auto_sources_and_legacy_binding(self):
        options = dict(LaunchGamePCRegion=dict(type='select', caseName='CN'),
                       LaunchGamePCLauncherPath=dict(type='select', caseName='Auto'))
        self.config['instances'][0]['tasks'].append(dict(taskName='__MXU_PRETASK__LaunchGamePC',
                                                       enabled=True, optionValues=options))
        self.save_config()
        command = f'"{self.launcher}" "%1"'
        for sources, legacy, error in [
                ([str(self.root), '', '', command], '', ''),
                (['', '', '', command], str(self.launcher), ''),
                (['', '', '', ''], str(self.launcher), '登记缺失'),
                ([str(self.root), str(self.root/'other'), '', command], '', '冲突'),
                ([str(self.root), '', '', command], str(self.root/'old/Launcher.exe'), '冲突')]:
            with self.subTest(sources=sources, legacy=legacy), patch.object(endfield_location, '_value', side_effect=sources):
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        maaend.read_profile(str(self.exe), legacy)
                else:
                    self.assertEqual(maaend.read_profile(str(self.exe), legacy).game, self.game)
        with patch.object(endfield_location, '_registered', return_value=self.launcher):
            self.game.unlink()
            with self.assertRaisesRegex(ValueError, '客户端'):
                maaend.game_location(str(self.exe), '')
            self.launcher.unlink()
            with self.assertRaisesRegex(ValueError, 'Launcher.exe'):
                maaend.game_location(str(self.exe), '')

    def test_protected_window_uses_archived_target_after_relocation(self):
        daily = maaend.Daily(self.root/'runs')
        daily.store.mkdir()
        key = 'b' * 32
        marker = dict(request_id=key, executable=str(self.exe))
        daily.lock.write_text(json.dumps(marker))
        target = dict(status='captured', window=41, pid=13, created='99', path=str(self.game))
        record_path = daily.store/f'{key}.json'
        record_path.write_text(json.dumps(dict(marker, game_target=target)))
        live = dict(name='Endfield.exe', path=str(self.game), pid=13, window=41, created=18)
        with patch.object(maaend.upstream_gui, '_processes', return_value=[live]), patch.object(
                maaend.game_window, 'check_target', return_value=target) as capture:
            self.config_path.unlink()
            self.assertEqual(daily.protected_window().executable, self.game)
            capture.assert_called_once_with(self.game, 'Endfield.exe', bound_window=41)
            capture.return_value = dict(target, created='100')
            with self.assertRaisesRegex(RuntimeError, '身份已变化'):
                daily.protected_window()
            record_path.write_text(json.dumps(marker))
            with self.assertRaisesRegex(RuntimeError, '缺少客户端身份'):
                daily.protected_window()
        self.assertTrue(daily.protected)

    def test_cli_target_and_destructive_task_block(self):
        content = self.config_path.read_bytes()
        profile = maaend.read_profile(str(self.exe), str(self.launcher))
        self.assertEqual(profile.arguments, ('--autostart', '--instance', '快速日常', '--quit-after-run'))
        self.assertEqual(profile.expected_count, 1)
        self.assertIn('F11', profile.stop_note)
        self.assertEqual(self.config_path.read_bytes(), content)
        self.config['instances'][0]['tasks'].append(dict(taskName='CloseGamePC', enabled=True))
        self.save_config()
        daily = maaend.Daily(self.root/'runs')
        with patch.object(zzz_cli, 'launch_elevated') as launch:
            with self.assertRaisesRegex(ValueError, '强制关游'):
                daily.start(str(self.exe), str(self.launcher))
            self.assertFalse(daily.protected)
            launch.assert_not_called()

    def test_first_tab_follows_saved_order_and_name(self):
        instances = self.config['instances']
        second = dict(instances[0], id='other', name='A')
        instances.append(second)
        instances[0]['name'] = 'Z 改名'
        self.config['lastActiveInstanceId'] = self.config['settings']['autoStartInstanceId'] = 'other'
        for expected in ('daily', 'other'):
            with self.subTest(expected=expected):
                self.save_config()
                before = self.config_path.read_bytes()
                profile = maaend.read_profile(str(self.exe), str(self.launcher))
                self.assertEqual(profile.instance, expected)
                self.assertEqual(profile.arguments[2], instances[0]['name'])
                self.assertEqual(self.config_path.read_bytes(), before)
            instances.reverse()

    def test_invalid_or_unsafe_first_tab_never_falls_back(self):
        first = self.config['instances'][0]
        other = dict(first, id='alternate', name='另一个')
        self.config['lastActiveInstanceId'] = 'alternate'
        for instances, error in [
                ([], '第一项'), ([None, other], '第一项'),
                ([dict(first, id=other['id']), other], 'ID'),
                ([dict(first, name=other['name']), other], '名称'),
                ([dict(first, tasks=[dict(taskName='CloseGamePC', enabled=True)]), other], '强制关游')]:
            with self.subTest(error=error):
                self.config['instances'] = instances
                self.save_config()
                with self.assertRaisesRegex(ValueError, error):
                    maaend.read_profile(str(self.exe), str(self.launcher))

    def test_batch_join_distinguishes_confirmed_failure_stop_and_unknown(self):
        def line(module, message):
            return f'[{STAMP}][INFO][mxu_lib::commands::{module}] {message}'
        rows = [
            line('maa_core', 'maa_create_instance success, instance_id: daily'),
            line('maa_core', 'ControllerPool miss: creating new controller for Win32 { handle: 123, ... }'),
            line('maa_agent', f'[start_tasks] Preparing task 0: entry={TASK}'),
            line('maa_agent', '[start_tasks] Task 0 submitted successfully, task_id: 200000001'),
            line('maa_agent', '[start_tasks] start_tasks_impl completed successfully, returning 1 task_ids'),
        ]
        expected, handle, _ = maaend.batch(rows, 'daily', STAMP)
        self.assertEqual(expected, {200000001: TASK})
        self.assertEqual(handle, 123)
        with self.assertRaisesRegex(ValueError, '实例不同'):
            maaend.batch(rows, 'other', STAMP)
        callbacks = maaend.Callbacks(55, STAMP)
        callbacks.feed([callback('Starting'), callback('Succeeded', pid=99, reason='completed')])
        self.assertEqual(callbacks.outcome(expected, 1)[0], 'unknown')
        for terminal, reason, state in (
                ('Succeeded', 'completed', 'success'), ('Succeeded', 'cancelled', 'unknown'),
                ('Failed', 'cancelled', 'unknown'),
                ('Failed', 'recognition failed', 'failed'), ('Succeeded', None, 'unknown')):
            with self.subTest(reason=reason):
                callbacks.end.clear()
                callbacks.feed([callback(terminal, reason=reason)])
                outcome, detail = callbacks.outcome(expected, 1)
                self.assertEqual(outcome, state)
                if reason == 'cancelled':
                    self.assertEqual(detail, TASK + '：任务取消，原因待复核')
                if state == 'failed':
                    self.assertIn(TASK + '：recognition failed', detail)
        callbacks.end.clear()
        callbacks.feed([callback('Succeeded', reason='completed')])
        self.assertEqual(callbacks.outcome(expected, 2)[0], 'unknown')
        callbacks.end.clear()
        callbacks.feed([callback('Succeeded', reason='completed', scope='other tasker')])
        self.assertEqual(callbacks.outcome(expected, 1)[0], 'unknown')
        self.assertIn('强制关游', callbacks.outcome({200000001: 'CloseGamePC'}, 1)[1])

    def test_rotated_essence_completion_and_missing_or_user_stop(self):
        task = 200000001
        entry = 'AutoEssenceSchedule'
        expected = {task: entry}
        begin = callback('Starting').replace(TASK, entry)
        end = callback('Succeeded', reason='cancelled').replace(TASK, entry)
        event = dict(task_id=task, name='AutoEssenceOnComplete', reason='cancelled',
                     action_details=dict(name='AutoEssenceOnComplete', action='StopTask', success=True))
        action = f'[{STAMP}][INF][Px55] [msg=Node.Action.Cancelled] [details={json.dumps(event)}]'
        reader = maaend.Callbacks(55, STAMP)
        reader.feed([begin])
        self.assertIn(entry, reader.outcome(expected, 1)[1])
        reader.feed([end, action.replace('Px55', 'Px56')])
        self.assertEqual(reader.outcome(expected, 1), ('unknown', entry + '：任务取消，原因待复核'))
        with gzip.open(self.root/'maafw.bak.2026.11.24-19.31.42.100.log.gz', 'wt') as stream:
            stream.write(action + '\n' + end + '\n')
        reader.read_rotations(self.root, STAMP)
        self.assertEqual(reader.outcome(expected, 1), ('success', ''))
        reader.feed([f'[{STAMP}][INF][Px55] [MaaTaskerPostStop] | enter'])
        self.assertEqual(reader.outcome(expected, 1)[0], 'stopped')

    def test_only_released_process_and_identified_window_can_close(self):
        daily = maaend.Daily(self.root/'runs')
        ticks = 134000000000000000
        process = Mock(pid=55, created=ticks)
        process.poll.return_value = (0, ticks + 10000000)
        with patch.object(zzz_cli, 'launch_elevated', return_value=process) as launch, patch.object(
                maaend, 'check_idle') as idle, patch.object(daily, 'logs', return_value=({200000001: TASK}, 55)), patch.object(
                maaend.game_window, 'check_target', return_value=dict(status='closed', reason='普通关闭')) as close:
            daily.start(str(self.exe), str(self.launcher))
            launch.assert_called_once_with(self.exe, arguments=daily.profile.arguments)
            daily.callbacks.outcome = Mock(return_value=('success', ''))
            idle.side_effect = RuntimeError('Agent 尚未退出')
            daily.poll(lambda: True)
            self.assertTrue(daily.protected)
            self.assertIn('Agent', daily.record['release_wait'])
            close.assert_not_called()
            idle.side_effect = None
            daily.target = dict(pid=42, created='2345', path=str(self.game), window=55)
            daily.poll(lambda: True)
            idle.assert_called_with(self.exe, parent_pid=55)
            close.assert_called_once_with(self.game, 'Endfield.exe', target=daily.target, verify_window=True,
                                          bound_window=55, exit_timeout=20, record_wait=True)
            self.assertEqual(daily.history()[0]['state'], 'success')
            self.assertFalse(daily.protected)
            process.close.assert_called_once()

    def test_unknown_keeps_protection_across_restart_and_recovery_never_closes(self):
        process = Mock(pid=55, created=134000000000000000)
        process.poll.return_value = (0, process.created + 10000000)
        with patch.object(zzz_cli, 'launch_elevated', return_value=process), patch.object(
                maaend, 'check_idle') as idle, patch.object(maaend.game_window, 'check_target') as close:
            daily = maaend.Daily(self.root/'runs')
            daily.start(str(self.exe), str(self.launcher))
            daily.poll(lambda: True)  # Missing upstream logs never imply success or permission to close.
            self.assertEqual(daily.record['state'], 'unknown')
            self.assertTrue(daily.protected)
            resumed = maaend.Daily(daily.store)
            self.assertTrue(resumed.protected)
            self.assertIsNone(resumed.process)
            idle.side_effect = RuntimeError('仍有 MaaEnd 占用')
            with self.assertRaises(RuntimeError):
                resumed.recover(str(self.exe))
            idle.side_effect = None
            before = resumed.history()[0]['error']
            resumed.recover(str(self.exe))
            self.assertEqual(resumed.history()[0]['error'], before)
            self.assertFalse(resumed.protected)
            self.assertEqual(resumed.history()[0]['state'], 'unknown')
            close.assert_not_called()

    def test_captures_only_the_window_bound_to_the_exact_game_process(self):
        daily = maaend.Daily(self.root/'runs')
        daily.profile = maaend.read_profile(str(self.exe), str(self.launcher))
        daily.record = {}
        snapshot = dict(status='captured', pid=55, path=str(self.game), created='638911232000000000', window=123)
        with patch.object(maaend.game_window, 'check_target', side_effect=[
                dict(status='blocked', reason='无法确认游戏主窗口归属'), snapshot]) as check:
            daily.capture_game(0)
            check.assert_not_called()
            daily.capture_game(123)
            self.assertIsNone(daily.target)
            self.assertIn('窗口归属', daily.capture_error)
            daily.capture_game(123)
            self.assertEqual(daily.target, snapshot)
            self.assertEqual(daily.record['game_target'], snapshot)
            check.assert_called_with(self.game, self.game.name, bound_window=123)

    def test_confirmed_stop_releases_session_and_keeps_game_open(self):
        process = Mock(pid=55, created=134000000000000000)
        process.poll.return_value = (0, process.created + 10000000)
        with patch.object(zzz_cli, 'launch_elevated', return_value=process), patch.object(
                maaend, 'check_idle'), patch.object(maaend.Daily, 'logs', return_value=({}, 0)), patch.object(
                maaend.game_window, 'check_target') as close:
            daily = maaend.Daily(self.root/'runs')
            daily.start(str(self.exe), str(self.launcher))
            daily.stop_requested = True
            daily.callbacks.stopped = True
            daily.poll(lambda: True)
            self.assertFalse(daily.protected)
            self.assertEqual(daily.record['state'], 'stopped')
            close.assert_not_called()

    def test_unexplained_cancellation_keeps_review_lock_and_never_closes_game(self):
        process = Mock(pid=55, created=134000000000000000)
        process.poll.return_value = (0, process.created + 10000000)
        with patch.object(zzz_cli, 'launch_elevated', return_value=process), patch.object(
                maaend, 'check_idle'), patch.object(maaend.Daily, 'logs', return_value=({200000001: TASK}, 55)), patch.object(
                maaend.game_window, 'check_target') as close:
            daily = maaend.Daily(self.root/'runs')
            daily.start(str(self.exe), str(self.launcher))
            daily.callbacks = maaend.Callbacks(55, STAMP)
            daily.callbacks.feed([callback('Starting'), callback('Succeeded', reason='cancelled')])
            daily.poll(lambda: True)
            self.assertTrue(daily.protected)
            self.assertEqual(daily.record['state'], 'unknown')
            self.assertIn('任务取消，原因待复核', daily.record['error'])
            self.assertEqual(daily.record['game_close']['status'], 'blocked')
            close.assert_not_called()

    def test_cancellation_does_not_hide_explicit_failure(self):
        reader = maaend.Callbacks(55, STAMP)
        other = 200000002
        reader.feed([callback('Starting'), callback('Succeeded', reason='cancelled'),
                     callback('Starting').replace('200000001', str(other)).replace(TASK, 'Other'),
                     callback('Failed', reason='recognition failed').replace('200000001', str(other)).replace(TASK, 'Other')])
        self.assertEqual(reader.outcome({200000001: TASK, other: 'Other'}, 2),
                         ('failed', 'Other：recognition failed'))

    def test_game_day_uses_beijing_boundary(self):
        before = datetime(2026, 11, 24, 19, 59, tzinfo=timezone.utc)
        after = datetime(2026, 11, 24, 20, 0, tzinfo=timezone.utc)
        self.assertEqual(maaend.game_day(before).isoformat(), '2026-11-24')
        self.assertEqual(maaend.game_day(after).isoformat(), '2026-11-25')
