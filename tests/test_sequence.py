"""队列只使用模拟会话；所有真实进程入口禁止调用。"""
import copy
import json
import os
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch, Mock
from ui.repeat import Previous

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QModelIndex
from PySide6.QtWidgets import QApplication, QAbstractItemView, QCheckBox, QPushButton
from games.launch_only import GAMES as LAUNCH_ONLY
from ui.sequence import QueueCheckError, Sequence, ORDER, load_order, load_participation, write, verdict, check_idle, check_step, close_failed_game

APP = QApplication.instance() or QApplication([])


def completed(game, key):
    if game == '1999':
        return dict(request_id=key, upstream_outcome='succeeded', entry_verified=True, exit_code=0,
                    execution_end=dict(ended=True, target_released=True), protection_released=True,
                    emulator_shutdown=dict(enabled=True, automatic=True, status='stopped'))
    if game == 'starrail':
        return dict(run_id=key, state='upstream_success', daily_state='upstream_success', terminal=True, worker='exited',
                    game_close=dict(enabled=True, status='closed'))
    return dict(request_id=key, state='success', session_ended=True, game_close=dict(enabled=True, status='closed'))


class FakeSession:
    def __init__(self, game, calls):
        self.game, self.calls = game, calls
        self.pending = self.busy = self.remote_busy = self.stop_requested = False
        self.run_id = self.record = self.last_result = self.launch = None
        self.entry_process = None
        self.cli = SimpleNamespace(record=None, process=None, protected=False)
        self.message = '模拟状态'
        self.can_stop = True
        self.stop_calls = 0
        self.stop_note = '请在 MaaEnd 中点击停止'

    def query(self, *args):
        return True

    def start(self, *args, **kwargs):
        self.calls.append(self.game)
        self.busy = True
        self.run_id = self.game + str(len(self.calls))
        self.record = dict(request_id=self.run_id)
        self.cli.record = self.record
        self.launch = object()
        return True

    def finish(self):
        self.busy = False
        self.last_result = self.record = self.cli.record = completed(self.game, self.run_id)
        self.launch = None

    def stop(self):
        self.stop_requested = True
        self.stop_calls += 1
        return True


class SequenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = []
        self.sessions = {g: FakeSession(g, self.calls) for g in ORDER}
        self.queue = Sequence(self.sessions, self.root)
        self.previous = patch.object(self.queue, 'previous_run', return_value=Previous(('today',))).start()
        self.addCleanup(self.queue.shutdown)
        blocker = patch('subprocess.Popen', side_effect=AssertionError('禁止真实进程'))
        blocker.start()
        self.addCleanup(blocker.stop)
        self.preflights = []
        def submit(*args):
            self.preflights.append(1)
            result = Future()
            if args[-1] == '1999':
                self.queue.settings['1999']['instance'] = 'default'
            result.set_result(None)
            return result
        self.submit = patch.object(self.queue.pool, 'submit', side_effect=submit).start()
        self.addCleanup(patch.stopall)

    def begin(self, order=ORDER):
        self.assertTrue(self.queue.start(order))
        self.queue.timer.stop()

    def ticks(self, count=6):
        for _ in range(count):
            self.queue.tick()

    def test_dispatched_nonfailure_blocks_settle_only_current_step(self):
        settled = []
        self.queue.step_finished.connect(settled.append)
        for enabled in (False, True):
            for outcome in ('blocked', 'interrupted', 'aborted', 'unknown'):
                with self.subTest(enabled=enabled, outcome=outcome):
                    settled.clear()
                    self.calls.clear()
                    rail = self.sessions['starrail'] = FakeSession('starrail', self.calls)
                    self.queue.continue_failed = enabled
                    self.begin(['starrail', 'zzz'])
                    self.ticks()
                    rail.finish()
                    rail.last_result.update(state=outcome, daily_state=outcome)
                    self.ticks()
                    self.assertEqual(settled, ['starrail'])
                    self.assertEqual(self.calls, ['starrail'])
                    self.assertFalse(self.queue.active)
                    self.assertFalse(self.queue.failed)
                    self.assertFalse(self.queue.done)
                    self.assertFalse(any(call.args[0] is close_failed_game for call in self.submit.call_args_list))

    def test_failed_step_keeps_selection_and_only_advances_with_confirmed_close(self):
        settled = []
        self.queue.step_finished.connect(settled.append)
        for enabled, close_result in ((False, None), (True, '已正常关闭'), (True, RuntimeError('原游戏仍在运行'))):
            self.calls.clear()
            settled.clear()
            self.sessions['zzz'] = FakeSession('zzz', self.calls)
            self.queue.continue_failed = enabled
            self.begin(['zzz', '1999'])
            self.ticks()
            session = self.sessions['zzz']
            session.finish()
            session.record.update(state='failed', error='直属应用失败')
            original = self.submit.side_effect
            def submit(fn, *args):
                if fn is not close_failed_game:
                    return original(fn, *args)
                self.assertTrue(enabled)
                future = Future()
                if isinstance(close_result, Exception):
                    future.set_exception(close_result)
                else:
                    future.set_result(close_result)
                return future
            self.submit.side_effect = submit
            self.ticks(10)
            if enabled and isinstance(close_result, str):
                self.assertEqual(self.calls, ['zzz', '1999'])
                self.sessions['1999'].finish()
                self.ticks()
                self.assertEqual(settled, ['1999'])
                self.assertIn('日常未全部完成', self.queue.message)
            else:
                self.assertEqual(self.calls, ['zzz'])
                self.assertFalse(settled)
            self.assertIn('直属应用失败', self.queue.results['zzz'])
            self.assertNotIn('zzz', self.queue.done)
            self.submit.side_effect = original

    def test_failed_close_uses_owned_pc_target_and_rechecks_release(self):
        game = 'endfield'
        s = self.sessions[game] = FakeSession(game, self.calls)
        target = dict(window=17, pid=25, created='222', path='Endfield.exe')
        s.cli.stop_requested = False
        s.cli.record = dict(request_id='id', state='failed', game_target=target, terminal_window=17,
                            session_ended=True, game_path='Endfield.exe', ended_at='end', pid=66, created_ticks=11)
        def close():
            return close_failed_game(game, s, 'id', {}, self.sessions, (), lambda: True)
        with patch('ui.sequence.check_idle') as idle, patch('games.game_window.check_target') as window:
            for result in ('closed', 'absent', 'unknown', 'blocked'):
                window.return_value = dict(status=result, reason='等待原进程')
                if result in ('closed', 'absent'):
                    self.assertIn('关闭' if result == 'closed' else '自然退出', close())
                else:
                    with self.assertRaisesRegex(ValueError, '等待原进程'):
                        close()
                window.assert_called_with('Endfield.exe', 'Endfield.exe', target=target, verify_window=True,
                                          verify_dispatch=True, bound_window=17)
            for field, invalid in [('state', 'blocked'), ('state', 'interrupted'), ('state', 'aborted'),
                                   ('state', 'unknown'), ('state', 'stopped'), ('terminal_window', 30),
                                   ('session_ended', False), ('request_id', 'other')]:
                window.reset_mock()
                with patch.dict(s.cli.record, {field: invalid}), self.assertRaises(ValueError):
                    close()
                window.assert_not_called()
            s.cli.process = object()
            with self.assertRaises(ValueError):
                close()
            window.assert_not_called()
            s.cli.process = None
            idle.side_effect = [RuntimeError('共享占用')]
            with self.assertRaisesRegex(RuntimeError, '共享占用'):
                close()
            window.assert_not_called()
            idle.side_effect = [None, RuntimeError('新占用')]
            window.return_value = dict(status='absent')
            with self.assertRaisesRegex(RuntimeError, '自然退出.*新占用'):
                close()

    def test_rail_and_zzz_use_only_ordinary_close(self):
        root = self.root
        rail = self.sessions['starrail']
        path = str(root/'StarRail.exe')
        rail.run_id = 'id'
        rail.summary_scope = {'account': 'mock'}
        target = dict(pid=22, created='100', path=path)
        rail.last_result = dict(run_id='id', daily_state='failed', ended_at='end',
                                game_close=dict(path=path, target=target))
        report = SimpleNamespace(ok=True, data=dict(active_run=None, recent_runs=[], game_path=path,
                                                    gui_running=True, cloud_game_enable=False))
        with patch('ui.sequence.check_idle'), patch('games.starrail.query_status', return_value=report), patch(
                'ui.data.read_snapshot', return_value=dict(daily_state='failed', verified_failure=True,
                                                         ended_at='end')), patch(
                'ui.data.confirm_summary_scope', return_value=rail.summary_scope), patch(
                'games.starrail_close._terminate_target', side_effect=AssertionError('禁止强制结束')), patch(
                'games.game_window.check_target', return_value=dict(status='absent')) as window:
            def close():
                return close_failed_game('starrail', rail, 'id', {'starrail': {'cli': 'fixture'}},
                                         self.sessions, (), lambda: True)
            self.assertIn('自然退出', close())
            self.assertEqual(window.call_count, 1)
            rail.stop_requested = True
            with self.assertRaises(ValueError):
                close()
            self.assertEqual(window.call_count, 1)
        z = self.sessions['zzz']
        z.cli.record = dict(request_id='id', state='failed', session_ended=True, pid=42, created_ticks=13,
                            ended_at='end', game_close=dict(target=target))
        z.cli.installation = SimpleNamespace(root=root)
        z.cli.profile = dict(fingerprint='group')
        z.cli._check_exclusive = Mock()
        path = str(root/'ZenlessZoneZero.exe')
        target['path'] = path
        with patch('ui.sequence.check_idle'), patch('games.zzz_support.read_profile', return_value=dict(
                fingerprint='group', group_known=True, game_path=path)), patch(
                'games.game_window.check_target', return_value=dict(status='closed')) as window:
            self.assertIn('已正常关闭', close_failed_game('zzz', z, 'id', {}, self.sessions, (), lambda: True))
            window.assert_called_once_with(path, 'ZenlessZoneZero.exe', target=target, verify_window=True,
                                           verify_dispatch=True, bound_window=None)
            self.assertEqual(z.cli._check_exclusive.call_count, 2)

    def test_m9a_failure_never_closes_emulator_or_unchecks_game(self):
        self.queue.continue_failed = True
        settled = []
        self.queue.step_finished.connect(settled.append)
        self.begin()
        self.ticks()
        s = self.sessions['1999']
        s.finish()
        s.record.update(upstream_outcome='failed', error='作业失败')
        self.ticks()
        self.assertFalse(self.queue.active)
        self.assertIn('普通关窗入口', self.queue.message)
        self.assertEqual(self.calls, ['1999'])
        self.assertFalse(settled)

    def test_stop_during_failure_cleanup_never_hands_off(self):
        self.queue.continue_failed = True
        self.begin(['zzz', '1999'])
        self.ticks()
        s = self.sessions['zzz']
        s.finish()
        s.record.update(state='failed', error='fixture')
        pending = Future()
        self.submit.side_effect = lambda *args: pending
        self.ticks()
        self.assertEqual(self.queue.stage, 'failure_close')
        self.queue.stop()
        self.ticks()
        self.assertTrue(self.queue.active)
        pending.set_result('已确认游戏自然退出')
        self.ticks()
        self.assertFalse(self.queue.active)
        self.assertEqual(self.calls, ['zzz'])
        self.assertIn('停止', self.queue.message)

    def test_failure_setting_persisted_in_settings_page(self):
        from ui.window import MainWindow
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
            try:
                self.assertFalse(w.settings_page.failure_choice.isChecked())
                w.settings_page.failure_choice.click()
                self.assertTrue(w.sequence.continue_failed)
            finally:
                w.close()
            q = Sequence(self.sessions, self.root)
            try:
                self.assertTrue(q.continue_failed)
            finally:
                q.shutdown()

    def test_default_and_saved_order_validation(self):
        path = self.root/'order.json'
        self.assertEqual(load_order(path), ORDER)
        for invalid in (['zzz']*3, {}, None, ['1999', 'zzz', 1]):
            write(path, invalid)
            self.assertEqual(load_order(path), ORDER)
        write(path, ORDER[::-1])
        self.assertEqual(load_order(path), ORDER[::-1])

    def test_sequence_waits_for_each_authoritative_completion_and_matches_saved_order(self):
        self.sessions['endfield'] = FakeSession('endfield', self.calls)
        order = ['zzz', 'endfield', 'starrail', '1999']
        settled = []
        self.queue.step_finished.connect(settled.append)
        self.begin(order)
        self.ticks(20)
        self.assertEqual(self.calls, order[:1])
        for index, game in enumerate(order):
            self.sessions[game].finish()
            self.ticks(10)
            self.assertEqual(self.calls, order[:index+2])
            self.assertEqual(settled, order[:index+1])
        self.assertFalse(self.queue.active)
        self.assertEqual(self.queue.done, order)
        self.assertEqual(self.queue.message, '全部完成')
        self.assertEqual(len(self.preflights), 5)  # 每次交接及整体结束重新核验。

    def test_repeat_confirmation_is_selected_once_and_expires_before_dispatch(self):
        runs = {'zzz': Previous(('today',), 'first', 'failed', '丽都城募失败'),
                '1999': Previous(('today',), 'second', 'unknown', '领取奖励失败')}
        self.previous.side_effect = lambda game, *_: runs[game]
        confirm = self.queue.confirm_repeat = Mock(return_value=False)
        self.assertFalse(self.queue.start(list(runs)))
        confirm.assert_called_once_with(runs)
        self.assertFalse(self.queue.active)
        self.assertFalse(self.queue.path.exists())
        confirm.reset_mock()
        confirm.return_value = True
        self.begin(list(runs))
        self.ticks()
        self.assertEqual(self.calls, ['zzz'])
        self.sessions['zzz'].finish()
        runs['1999'] = Previous(('today',), 'changed', 'unknown')
        self.ticks(10)
        self.assertEqual(self.calls, ['zzz'])
        self.assertFalse(self.queue.active)
        self.assertEqual(self.queue.done, ['zzz'])
        self.assertFalse(self.queue.skipped)
        self.assertIn('重新检查', self.queue.block_reason)
        confirm.assert_called_once()

    def test_repeat_day_change_during_prepare_interrupts_without_settlement(self):
        settled = []
        self.queue.step_finished.connect(settled.append)
        self.previous.return_value = Previous(('today',), 'old', 'stopped')
        self.queue.confirm_repeat = Mock(return_value=True)
        self.begin(['1999'])
        self.ticks(2)
        self.assertEqual(self.queue.stage, 'prepare')
        self.previous.return_value = Previous(('tomorrow',))
        self.ticks()
        self.assertFalse(self.calls or settled or self.queue.active)
        self.queue.confirm_repeat.assert_called_once()

    def test_stale_request_takes_priority_over_preflight_skip(self):
        self.begin(['zzz', '1999'])
        self.ticks(1)
        self.previous.return_value = Previous(('today',), 'new', 'unknown')
        self.queue.check = Future()
        self.queue.check.set_result('前检失败')
        self.ticks()
        self.assertFalse(self.calls or self.queue.skipped or self.queue.active)
        self.assertIn('重新检查', self.queue.block_reason)

    def test_selected_games_only_run_in_order_and_keep_global_occupancy_guard(self):
        write(self.root/'m9a_settings.json', dict(executable='fixture', instance='default', close_mumu=False))
        for invalid in ([], ['zzz', 'zzz'], ['other']):
            with self.assertRaises(ValueError):
                self.queue.start(invalid)
        self.sessions['1999'].busy = True
        self.assertFalse(self.queue.start(['zzz', 'starrail']))
        self.sessions['1999'].busy = False
        order = ['zzz', 'starrail']
        self.begin(order)
        order.reverse()  # 开始时已固定顺序。
        for game in ('zzz', 'starrail'):
            self.ticks(10)
            self.assertEqual(self.calls[-1], game)
            self.sessions[game].finish()
        self.ticks(10)
        self.assertEqual(self.calls, ['zzz', 'starrail'])
        self.assertEqual(self.queue.done, self.calls)
        self.assertFalse(self.queue.active)
        self.assertEqual(self.queue.message, '全部完成')
        self.assertEqual(len(self.preflights), 3)

    def test_failed_stopped_unknown_and_unreleased_do_not_advance(self):
        self.sessions['endfield'] = FakeSession('endfield', self.calls)
        for game in (*ORDER, 'endfield'):
            s = self.sessions[game]
            s.start()
            s.finish()
            good = copy.deepcopy(s.record)
            self.assertEqual(verdict(game, s, s.run_id)[0], 'pass')
            field = {'1999': 'upstream_outcome', 'starrail': 'daily_state'}.get(game, 'state')
            for value in ('failed', 'stopped', 'unknown'):
                s.record[field] = value
                self.assertEqual(verdict(game, s, s.run_id)[0], 'block')
            s.last_result = s.record = s.cli.record = copy.deepcopy(good)
            s.busy = True
            self.assertEqual(verdict(game, s, s.run_id)[0], 'wait')
            s.busy = False
            close = s.record['emulator_shutdown' if game == '1999' else 'game_close']
            close['enabled'] = False
            self.assertEqual(verdict(game, s, s.run_id)[0], 'block')
            close['enabled'], close['status'] = True, 'unknown'
            self.assertEqual(verdict(game, s, s.run_id)[0], 'block')
        self.calls.clear()
        self.begin()
        self.ticks()
        self.sessions['1999'].finish()
        self.sessions['1999'].record['upstream_outcome'] = 'failed'
        self.ticks()
        self.assertEqual(self.calls, ['1999'])
        self.assertFalse(self.queue.active)

    def test_stop_sends_existing_interface_once_and_never_advances(self):
        self.begin(['starrail', '1999', 'zzz'])
        self.ticks()
        self.queue.stop()
        self.ticks()
        self.assertEqual(self.sessions['starrail'].stop_calls, 1)
        self.assertTrue(self.queue.active)
        self.sessions['starrail'].finish()
        self.ticks()
        self.assertEqual(self.calls, ['starrail'])
        self.assertFalse(self.queue.active)

    def test_unknown_m9a_keeps_waiting_without_owned_exit_and_inventory(self):
        self.begin(['1999', 'zzz'])
        self.ticks()
        session = self.sessions['1999']
        record = dict(session.record, session_status='ended', entry_verified=True, exit_code=0,
                      upstream_outcome='unknown', execution_end=dict(ended=True, target_released=True,
                      source='owned_process_exit+inventory'))
        for missing in (dict(exit_code=None), dict(entry_verified=False), dict(session_status='waiting_agents'),
                        dict(execution_end=dict(ended=True, target_released=None))):
            session.record = dict(record, **missing)
            self.queue.tick()
            self.assertTrue(self.queue.active)
            self.assertEqual(self.calls, ['1999'])
        session.record = record
        self.queue.stop()
        self.queue.tick()
        self.assertFalse(self.queue.active)
        self.assertIn('队列已停止', self.queue.message)
        self.assertTrue(session.busy)
        self.assertEqual(self.calls, ['1999'])

    def test_manual_stop_games_wait_for_release(self):
        self.begin()
        self.ticks()
        self.queue.stop()
        self.ticks()
        self.assertIn('M9A 内停止', self.queue.message)
        self.assertEqual(self.sessions['1999'].stop_calls, 0)
        self.sessions['1999'].finish()
        self.ticks()
        self.assertEqual(self.queue.done, [])
        self.assertEqual(self.calls, ['1999'])

        endfield = self.sessions['endfield'] = FakeSession('endfield', self.calls)
        self.begin(['endfield', 'starrail'])
        self.ticks()
        self.queue.stop()
        self.ticks()
        self.assertIn('MaaEnd 中点击停止', self.queue.message)
        self.assertEqual(endfield.stop_calls, 1)
        endfield.finish()
        self.ticks()
        self.assertEqual(self.calls, ['1999', 'endfield'])

    def test_restart_never_resumes_and_unknown_inventory_blocks_start(self):
        self.begin()
        restored = Sequence(self.sessions, self.root)
        self.addCleanup(restored.shutdown)
        self.assertFalse(restored.active)
        self.assertIn('中断', restored.message)
        restored.tick()
        self.assertEqual(self.calls, [])
        failed = Future()
        failed.set_exception(RuntimeError('未知执行占用'))
        self.submit.side_effect = lambda *args: failed
        self.ticks()
        self.assertFalse(self.queue.active)
        self.assertIn('未知执行占用', self.queue.message)
        self.assertEqual(self.calls, [])

    def test_unselected_task_settings_are_not_needed_for_occupancy(self):
        write(self.root/'m9a_settings.json', {'executable': 'fixture', 'instance': None})
        write(self.root/'settings.json', {'cli': 'm7a.exe', 'task': None})
        self.begin(['zzz'])
        self.assertEqual(self.queue.settings['1999']['executable'], 'fixture')
        self.assertEqual(self.queue.settings['starrail']['cli'], 'm7a.exe')

    def test_legacy_m9a_preference_uses_cleanup_and_duplicate_start_is_rejected(self):
        write(self.root/'m9a_settings.json', dict(executable='fixture', instance='default', close_mumu=False))
        self.begin()
        self.assertTrue(self.queue.settings['1999']['close_mumu'])
        self.assertTrue(self.queue.settings['1999']['quit_m9a'])
        self.assertFalse(self.queue.start(ORDER[::-1]))
        self.assertEqual(self.queue.order, ORDER)

    def test_old_identity_manual_recovery_and_live_worker_cannot_pass(self):
        for g in ORDER:
            s = self.sessions[g]
            s.start()
            s.finish()
            self.assertEqual(verdict(g, s, 'old-id')[0], 'block')
        self.sessions['1999'].record['manual_end_confirmed'] = True
        self.sessions['starrail'].last_result['worker'] = 'alive'
        self.sessions['zzz'].cli.record['recovery'] = {'source': 'manual'}
        for g in ORDER:
            self.assertEqual(verdict(g, self.sessions[g], self.sessions[g].run_id)[0], 'block')

    def prepare_rail_files(self):
        cli = self.root / 'm7a.exe'
        for name in ('m7a.exe', 'March7th Assistant.exe', 'assets/config/version.txt', 'userdata/config.yaml'):
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        self.queue.settings['starrail']['cli'] = str(cli)
        return cli

    def test_missing_rail_config_blocks_only_selected_game_but_idle_proof_is_global(self):
        from games import starrail
        self.begin(['1999'])
        cli = self.prepare_rail_files()
        (cli.parent/'userdata/config.yaml').unlink()
        self.sessions['1999'].store = self.root/'m9a'
        self.sessions['zzz'].store = self.root/'zzz'
        self.sessions['zzz'].cli._check_exclusive = Mock()
        status = starrail.CommandResult((), 0, data=dict(schema=1, active_run=None, recent_runs=[]))
        with patch('games.m9a.active_request', return_value=None), patch('games.m9a.related_processes', return_value=[]), patch(
                'games.upstream_gui._processes', return_value=[]), patch('games.starrail._execute', return_value=status):
            check_idle(self.queue.settings, self.sessions)
            status.data['active_run'] = {'pid': 10}
            with self.assertRaisesRegex(QueueCheckError, '崩铁 · 上游执行占用未释放'):
                check_idle(self.queue.settings, self.sessions)
            status.error = '模拟查询失败'
            with self.assertRaisesRegex(QueueCheckError, '崩铁 · 执行占用未确认.*模拟查询失败'):
                check_idle(self.queue.settings, self.sessions)
            status.error = None
            status.data['active_run'] = None
            write(self.root/'settings.json', dict(cli=str(cli), task='routine'))
            self.assertIn('config.yaml', check_step(self.root, self.queue.settings, self.sessions, (), 'starrail'))

    def test_deferred_config_and_settlement(self):
        self.sessions['endfield'] = FakeSession('endfield', self.calls)
        write(self.root/'m9a_settings.json', dict(executable='m', instance=None))
        write(self.root/'launch_only.json', dict(arknights=7, endfield='game'))
        order = ['endfield', 'starrail', '1999', 'zzz']
        settled = []
        self.queue.step_finished.connect(settled.append)
        def submit(fn, *args):
            future = Future()
            future.set_result(fn(*args))
            return future
        self.submit.side_effect = submit
        self.sessions['starrail'].pending = True
        self.sessions['starrail'].pending_kind = 'history'
        with patch('ui.sequence.check_idle'), patch('games.maaend.read_profile', return_value=SimpleNamespace(launcher='game')), patch(
                'games.starrail.validate_cli', side_effect=FileNotFoundError('config.yaml')) as validate:
            self.begin(order)
            self.ticks()
            validate.assert_not_called()
            self.assertEqual(self.calls, ['endfield'])
            self.sessions['starrail'].pending = False
            self.sessions['endfield'].finish()
            self.ticks(20)
            self.assertEqual(self.calls, ['endfield', 'zzz'])
            self.sessions['zzz'].finish()
            self.ticks()
            self.assertEqual(settled, ['endfield', 'zzz'])
            self.assertEqual(list(self.queue.skipped), ['starrail', '1999'])
            self.assertIn('config.yaml', self.queue.message)
            self.assertIn('日常未全部完成', self.queue.message)

    def test_recheck_after_confirmed_start_failure(self):
        self.begin(['starrail', 'zzz'])
        rail = self.sessions['starrail']
        def reject(*args, **kwargs):
            self.calls.append('starrail')
            rail.not_launched = True
            rail.message = '创建 worker 失败'
            return True  # 后台请求已受理，创建进程失败。
        rail.start = reject
        self.ticks(10)
        self.assertEqual(self.calls, ['starrail', 'zzz'])
        self.assertIn('确认未启动', self.queue.skipped['starrail'])

    def test_partial_start_or_failed_skip_check_never_dispatches(self):
        for confirmed in (False, True):
            self.calls.clear()
            self.begin(['starrail', 'zzz'])
            rail = self.sessions['starrail']
            def reject(*args, **kwargs):
                self.calls.append('starrail')
                rail.not_launched = confirmed
                return True
            rail.start = reject
            self.ticks(3)  # 全局检查、query、提交；尚未消费启动结果。
            self.assertEqual(self.queue.stage, 'submitted')
            with patch.object(self.queue.pool, 'submit') as submit:
                failed = Future()
                failed.set_exception(RuntimeError('未知共享占用'))
                submit.return_value = failed
                self.ticks(10)
            self.assertEqual(self.calls, ['starrail'])
            self.assertFalse(self.queue.active)
            self.assertFalse(self.queue.skipped)

    def test_adapter_failure_requires_prelaunch_evidence_and_release(self):
        for game in ('zzz', 'endfield'):
            for attempted in (False, True):
                session = self.sessions[game] = FakeSession(game, self.calls)
                def reject(*args, **kwargs):
                    session.start_error = '启动前配置已变化'
                    session.cli.launch_attempted = attempted
                    return True
                session.start = reject
                self.begin([game])
                self.ticks(12)
                self.assertEqual(game in self.queue.skipped, not attempted)
                self.assertFalse(self.queue.done)
                self.assertFalse(self.queue.active)

    def test_invalid_last_endfield_profile_and_non_diagnostic_pending(self):
        self.sessions['endfield'] = FakeSession('endfield', self.calls)
        rail = self.sessions['starrail']
        rail.pending, rail.pending_kind = True, 'start'
        self.assertFalse(self.queue.start(['zzz', 'endfield']))
        rail.pending = False
        def submit(fn, *args):
            result = Future()
            result.set_result(fn(*args))
            return result
        self.submit.side_effect = submit
        with patch('ui.sequence.check_idle'), patch('games.maaend.read_profile', side_effect=ValueError('首项不合规')) as profile:
            self.begin(['zzz', 'endfield'])
            self.ticks()
            profile.assert_not_called()
            self.sessions['zzz'].finish()
            self.ticks(12)
            self.assertEqual(self.calls, ['zzz'])
            self.assertIn('首项不合规', self.queue.results['endfield'])

    def test_preflight_checks_all_three_and_fails_closed(self):
        self.begin()
        self.prepare_rail_files()
        m = self.sessions['1999']
        z = self.sessions['zzz']
        m.store = self.root/'m9a'
        z.store = self.root/'zzz'
        z.cli._check_exclusive = Mock()
        with patch('games.upstream_gui._processes', return_value=[]), patch('games.m9a.active_request', return_value=None), patch('games.m9a.related_processes', return_value=[]), patch(
                'ui.session.Session._read_status', return_value=(SimpleNamespace(ok=True, data={'active_run': None}), False)):
            check_idle(self.queue.settings, self.sessions)
            z.cli._check_exclusive.assert_called_once()
            # The first verified location binds subsequent dispatch even when the old field is empty.
            self.sessions['endfield'] = FakeSession('endfield', self.calls)
            end = dict(executable='MaaEnd.exe', launcher='', selected=True)
            self.queue.settings['endfield'] = end
            pinned = self.root/'Launcher.exe'
            with patch('games.maaend.read_profile', return_value=SimpleNamespace(launcher=pinned)) as profile:
                write(self.root/'launch_only_upstream.json', {'endfield': 'MaaEnd.exe', 'arknights': 7})
                check_idle(self.queue.settings, self.sessions)
                profile.assert_not_called()
                check_step(self.root, self.queue.settings, self.sessions, (), 'endfield')
                profile.assert_called_once_with('MaaEnd.exe', '')
                self.assertEqual(end['launcher'], str(pinned))
                profile.side_effect = ValueError('位置冲突')
                self.assertIn('位置冲突', check_step(self.root, self.queue.settings, self.sessions, (), 'endfield'))
            z.cli._check_exclusive.side_effect = RuntimeError('23001 未知监听')
            with self.assertRaisesRegex(RuntimeError, '23001'):
                check_idle(self.queue.settings, self.sessions)

    def test_unknown_worker_and_surviving_child_block_even_with_success_record(self):
        self.begin()
        self.prepare_rail_files()
        self.sessions['1999'].store = self.root/'m9a'
        self.sessions['zzz'].store = self.root/'zzz'
        self.sessions['zzz'].cli._check_exclusive = Mock()
        with patch('games.m9a.active_request', return_value=None), patch('games.m9a.related_processes', return_value=[]), patch(
                'ui.session.Session._read_status', return_value=(SimpleNamespace(ok=True, data={'active_run': None}), False)), patch(
                'games.upstream_gui._processes', return_value=[{'pid': 99, 'path': None}]) as processes:
            with self.assertRaisesRegex(RuntimeError, '三月七执行器'):
                check_idle(self.queue.settings, self.sessions)
            processes.return_value = []
            self.sessions['starrail'].run_id = 'mock-run'
            with patch('games.starrail.read_run_record', return_value=SimpleNamespace(raw={'run_id': 'mock-run', 'pid': 123, 'pid_create_time': 1.0})), patch(
                    'ui.data.worker_state', return_value='exited') as worker, patch(
                    'games.zzz_support.system_snapshot', return_value={'processes': [{'pid': 124, 'parent': 123}]}):
                with self.assertRaisesRegex(RuntimeError, '子进程'):
                    check_idle(self.queue.settings, self.sessions, ('starrail',))
                worker.return_value = 'unknown'
                with self.assertRaisesRegex(RuntimeError, '身份未确认'):
                    check_idle(self.queue.settings, self.sessions, ('starrail',))

    def test_handoff_rechecks_occupancy_and_stop_during_query_does_not_submit(self):
        self.begin()
        self.ticks()
        self.sessions['1999'].finish()
        failed = Future()
        failed.set_exception(RuntimeError('交接前发现新占用'))
        self.submit.side_effect = lambda *args: failed
        self.ticks()
        self.assertEqual(self.calls, ['1999'])
        self.assertFalse(self.queue.active)
        pending = Future()
        self.submit.side_effect = lambda *args: pending
        self.begin()
        self.queue.tick()
        self.queue.stop()
        self.ticks()
        pending.set_result(None)
        self.ticks()
        self.assertEqual(self.calls, ['1999'])

    def test_state_save_failure_never_submits_and_readonly_pending_does_not_abort(self):
        with patch.object(self.queue, 'persist', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.queue.start(ORDER)
        self.assertFalse(self.queue.active)
        self.assertEqual(self.calls, [])
        self.begin()
        self.sessions['starrail'].pending = True
        self.ticks()
        self.assertTrue(self.queue.active)
        self.assertEqual(self.calls, [])
        self.sessions['starrail'].pending = False
        self.ticks()
        self.assertEqual(self.calls, ['1999'])
        self.sessions['1999'].finish()
        self.sessions['starrail'].query = lambda *args: False
        self.ticks()
        self.assertFalse(self.queue.active)
        self.assertIn('启动被阻止', self.queue.message)
        self.assertEqual(self.calls, ['1999'])


class SequenceGuiTests(unittest.TestCase):
    def test_drag_persists_restart_restores_and_queue_guards_all_launchers(self):
        from ui.window import MainWindow
        with tempfile.TemporaryDirectory() as folder, patch('ui.session.read_history', return_value=[]), patch(
                'ui.m9a_session.m9a_result.read_today', return_value=None), patch('subprocess.Popen', side_effect=AssertionError('禁止真实进程')):
            path = Path(folder)/'settings.json'
            (Path(folder)/'sequence_order.json').write_text(json.dumps(ORDER), encoding='utf-8')
            write(Path(folder)/'sequence_participation.json', dict.fromkeys(ORDER, True))
            windows = []
            try:
                w = MainWindow(settings_path=path)
                windows.append(w)
                APP.processEvents()
                self.assertEqual(w.selected_sequence_order(), ORDER)
                self.assertEqual(set(w.switch_widgets), {'1999', 'zzz'})
                with patch.object(w, 'switch_action') as action:
                    w.switch_widgets['1999'][2]['new'].click()
                    action.assert_called_once_with('1999', 'new')
                w.overview_checks['zzz'].click()
                self.assertEqual(w.overview_order(), [*ORDER, *LAUNCH_ONLY])
                self.assertEqual(load_order(w.order_path), ORDER)
                self.assertFalse(load_participation(w.participation_path)['zzz'])
                row = w.overview_list.itemWidget(w.overview_list.item(0))
                w.overview_results['1999'][0].setText('对应 1999 的结果')
                self.assertTrue(w.overview_list.model().moveRow(QModelIndex(), 0, QModelIndex(), 3))
                self.assertTrue(w.overview_list.model().moveRow(QModelIndex(), 3, QModelIndex(), 0))
                self.assertTrue(w.overview_list.model().moveRow(QModelIndex(), 4, QModelIndex(), 3))
                order = ['arknights', 'starrail', 'zzz', 'endfield', '1999']
                self.assertEqual(load_order(w.order_path, LAUNCH_ONLY), order)
                self.assertIs(w.overview_list.itemWidget(w.overview_list.item(4)), row)
                self.assertTrue(row.isAncestorOf(w.overview_checks['1999']))
                self.assertTrue(row.isAncestorOf(w.overview_results['1999'][0]))
                self.assertEqual(w.overview_results['1999'][0].text(), '对应 1999 的结果')
                with patch.object(w, 'show_detail') as detail:
                    row.findChild(QPushButton, 'GameName').click()
                    detail.assert_called_once_with('1999')
                with patch.object(w, 'open_upstream') as upstream, patch.object(w, 'open_game') as open_game:
                    for i, game in enumerate(order):
                        moved = w.overview_list.itemWidget(w.overview_list.item(i))
                        moved.findChild(QPushButton, 'OpenLibraryUpstream').click()
                        moved.findChild(QPushButton, 'OpenLibraryGame').click()
                        upstream.assert_called_with(game)
                        open_game.assert_called_with(game)
                other = MainWindow(settings_path=path)
                windows.append(other)
                self.assertEqual(other.overview_order(), order)
                self.assertEqual(other.selected_sequence_order(), ['starrail', '1999'])
                item = other.overview_list.item(0)
                fixed_check = other.overview_list.itemWidget(item).findChild(QCheckBox)
                fixed_check.click()
                self.assertFalse(fixed_check.isEnabled())
                self.assertFalse(fixed_check.isChecked())
                other.overview_checks['endfield'].click()
                self.assertEqual(other.selected_sequence_order(), ['starrail', 'endfield', '1999'])
                self.assertTrue(load_participation(other.participation_path)['endfield'])
                other.overview_checks['endfield'].click()
                with patch.object(other.sequence, 'start', return_value=True) as start:
                    other.start_sequence()
                    start.assert_called_once_with(['starrail', '1999'])
                other.session.remote_busy = False
                other.update_controls()
                self.assertTrue(other.start_button.isEnabled())
                other.overview_checks['starrail'].click()
                other.overview_checks['1999'].click()
                self.assertFalse(other.sequence_start.isEnabled())
                self.assertIn('请至少勾选一款', other.sequence_label.text())
                self.assertEqual(other.overview_order(), order)
                self.assertTrue(other.start_button.isEnabled())
                w.sequence.active = True
                w.sequence.order = w.selected_sequence_order()
                w.update_sequence()
                self.assertEqual(w.library_state.text(), '运行中')
                self.assertTrue(w.stop_button.isEnabled())
                w.sequence.stopping = True
                w.update_sequence()
                self.assertEqual(w.library_state.text(), '停止中')
                self.assertEqual(w.overview_list.dragDropMode(), QAbstractItemView.DragDropMode.NoDragDrop)
                self.assertFalse(any(check.isEnabled() for check in w.overview_checks.values()))
                w.overview_checks['1999'].click()
                self.assertEqual(w.selected_sequence_order(), ['starrail', '1999'])
                for b in (w.start_button, w.m9a_start, w.zzz_start, w.endfield_start):
                    self.assertFalse(b.isEnabled())
                with patch.object(w.session, 'start') as sr, patch.object(w.m9a_session, 'start') as m, patch.object(w.zzz_session, 'start') as z:
                    w.start_task()
                    w.start_m9a()
                    w.start_zzz()
                    self.assertFalse(sr.called or m.called or z.called)
                self.assertTrue(w._upstream_protected('1999', Path('fixture')))
                w.sequence.finish('模拟结束')
                self.assertEqual(w.overview_list.dragDropMode(), QAbstractItemView.DragDropMode.InternalMove)
                self.assertTrue(all(check.isEnabled() for check in w.overview_checks.values()))
                self.assertFalse(w.stop_button.isEnabled())
                self.assertFalse(hasattr(w, "sequence_stop"))
            finally:
                for w in windows:
                    w.sequence.shutdown()
                    w.session.shutdown()
                    w.m9a_session.shutdown()
                    w.zzz_session.shutdown()
                    w.maaend_session.shutdown()
                    w.upstream_pool.shutdown(wait=True)
                    w.deleteLater()
