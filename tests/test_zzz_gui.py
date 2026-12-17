import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from temp_cleanup import FixtureDirectory
import time
from types import SimpleNamespace
import unittest
from PySide6.QtWidgets import QPushButton
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLabel, QMessageBox, QPlainTextEdit
from config import load_zzz_settings, save_zzz_settings
from games import zzz_support as zzz, zzz_cli, zzz_log
from ui.zzz_session import ZZZSession
from ui.window import MainWindow
from test_zzz_cli import closed_unknown_record, completed_apps, finish, prefix_with_launcher

APP = QApplication.instance() or QApplication([])


class ZZZGuiTests(unittest.TestCase):
    def setUp(self):
        self.temp = FixtureDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.session = ZZZSession(store=self.root/'http')
        self.addCleanup(self.session.shutdown)
        # 即使测试遗漏mock，也不允许任何真实进程或网络调用。
        for name in ('games.zzz_support.subprocess.Popen', 'games.zzz_support.subprocess.run'):
            blocker = patch(name, side_effect=AssertionError('真实调用禁止执行'))
            blocker.start()
            self.addCleanup(blocker.stop)

    def wait(self):
        deadline = time.monotonic()+3
        while time.monotonic() < deadline:
            APP.processEvents()
            if not self.session.pending:
                return
            time.sleep(.005)
        self.fail('后台调用未返回')

    def window(self, inspect=False):
        (self.root/'settings.json').write_text(json.dumps(dict(cli=str(self.root/'m7a.exe'), task='routine')))
        with patch('ui.session.read_history', return_value=[]):
            window = MainWindow(inspect=inspect, settings_path=self.root/'settings.json', zzz_session=self.session)
            APP.processEvents()
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.m9a_session.shutdown)
        self.addCleanup(window.deleteLater)
        return window

    def test_config_round_trip_and_no_new_dependency_list(self):
        path = self.root/'settings.json'
        self.assertEqual(load_zzz_settings(path)['python'], os.getenv('GAMEBOX_ZZZ_PYTHON'))
        self.assertTrue(load_zzz_settings(path)['close_game'])
        path.write_text(json.dumps(dict(root='C:/upstream', python='C:/env/python.exe')))
        self.assertTrue(load_zzz_settings(path)['close_game'])
        save_zzz_settings('C:/upstream', 'C:/env/python.exe', path, close_game=False)
        self.assertEqual(load_zzz_settings(path), dict(root='C:/upstream', python='C:/env/python.exe', close_game=True))
        save_zzz_settings('C:/upstream', path=path)
        self.assertEqual(load_zzz_settings(path)['python'], 'C:/env/python.exe')
        with self.assertRaisesRegex(ValueError, '旧会话'):
            save_zzz_settings('C:/moved', path=path)
        fresh = self.root / 'new_settings.json'
        save_zzz_settings('C:/moved', path=fresh)
        self.assertIsNone(load_zzz_settings(fresh)['python'])
        self.assertNotIn('python', json.loads(fresh.read_bytes()))
        path.write_text('[]')
        with self.assertRaises(ValueError):
            load_zzz_settings(path)


    def test_missing_record_after_restart_keeps_request_guard(self):
        zzz._exclusive(self.session.store/'active.json', {'request_id':'missing'})
        other=ZZZSession(store=self.session.store)
        self.addCleanup(other.shutdown)
        self.assertTrue(other.busy)
        self.assertIn('保护', other.message)

    def test_inspect_controls_disabled_no_process_or_post(self):
        window=self.window(inspect=True)
        window.show_detail('zzz')
        self.assertFalse(window.zzz_start.isEnabled())
        self.assertFalse(window.stop_button.isEnabled())
        self.assertEqual(window.stop_button.text(), '停止')
        self.assertFalse(hasattr(window, 'zzz_prepare'))
        self.assertFalse(hasattr(window, 'zzz_close_service'))
        window.start_zzz()
        self.assertFalse(self.session.pending)

    def test_start_click_submits_once_to_cli_without_confirmation(self):
        window = self.window()
        window.show_detail('zzz')
        self.assertTrue(window.zzz_start.isEnabled())
        with patch('ui.window.QMessageBox.question', return_value=QMessageBox.StandardButton.No) as question, patch.object(
                self.session.cli, 'start', return_value=None) as start:
            window.zzz_start.click()
            self.assertFalse(window.zzz_start.isEnabled())
            window.start_zzz()
            self.wait()
            start.assert_called_once_with(window.saved['zzz']['root'], window.saved['zzz']['python'], self.session.store, close_game=True)
            question.assert_not_called()

    def test_repeat_cancel_accept_stale_and_protection(self):
        save_zzz_settings(self.root, self.root/'env/python.exe', self.root/'zzz_settings.json')
        window = self.window()
        folder = self.session.cli.store / 'requests'
        folder.mkdir(parents=True, exist_ok=True)
        record = closed_unknown_record(Path(window.saved['zzz']['root']))
        record.update(started_at=datetime.now().astimezone().isoformat(), error='未确认日常开始')
        path = folder / (record['request_id'] + '.json')
        with patch.object(window, 'detail_message', return_value=False) as dialog, patch.object(
                self.session, 'start', return_value=True) as start:
            for state in ('unknown', 'failed', 'stopped'):
                record['state'] = state
                path.write_text(json.dumps(record))
                window.start_zzz()
                self.assertIn('绝区零', dialog.call_args.args[2])
                self.assertIn('未确认日常开始', dialog.call_args.args[2])
            self.assertEqual(dialog.call_count, 3)
            original = path.read_bytes()
            dialog.reset_mock()
            self.session.occupancy_unknown = True
            window.start_zzz()
            dialog.assert_not_called()
            self.session.occupancy_unknown = False
            dialog.side_effect = lambda *a, **kw: setattr(self.session, 'busy', True) or True
            window.start_zzz()
            self.session.busy = False
            start.assert_not_called()
            dialog.side_effect = None
            dialog.return_value = True
            window.start_zzz()
            start.assert_called_once()
            self.assertEqual(path.read_bytes(), original)
            start.reset_mock()

            def change(*args, **kwargs):
                new = dict(record, request_id='b'*32)
                (folder / (new['request_id'] + '.json')).write_text(json.dumps(new))
                return True

            dialog.side_effect = change
            window.start_zzz()
            start.assert_not_called()
            self.assertIn('重新检查', dialog.call_args.args[2])

    def test_other_game_protection_blocks_direct_submission(self):
        window = self.window()
        for session in (window.session, window.m9a_session, self.session):
            with self.subTest(session=type(session).__name__), patch.object(self.session, 'start') as start:
                session.busy = True
                window.start_zzz()
                start.assert_not_called()
                session.busy = False

    def test_direct_start_checks_upstream_occupancy_before_elevation(self):
        save_zzz_settings(str(self.root), 'C:/env/python.exe', self.root/'zzz_settings.json')
        window = self.window()
        window.show_detail('zzz')
        (self.root/zzz_cli.EXE).touch()
        snapshot = {'processes': [{'pid': 135, 'name': zzz_cli.EXE}], 'listeners': []}
        with patch('games.zzz_support.system_snapshot', return_value=snapshot) as scan, patch(
                'games.zzz_cli.launch_elevated') as launch:
            window.zzz_start.click()
            self.wait()
            scan.assert_called_once()
            launch.assert_not_called()
        self.assertIn('PID 135', self.session.message)
        self.assertFalse(self.session.cli.protected)

    def test_zzz_saved_identity_and_default_cleanup_at_dispatch(self):
        path = self.root/'zzz_settings.json'
        save_zzz_settings(str(self.root), 'C:/env/python.exe', path, close_game=False)
        original = path.read_bytes()
        window = self.window()
        self.assertFalse(hasattr(window, 'zzz_close_game'))
        with patch.object(self.session.cli, 'start', return_value=None) as start:
            window.start_zzz()
            self.wait()
            start.assert_called_once_with(str(self.root), 'C:/env/python.exe', self.session.store, close_game=True)
        self.assertEqual(path.read_bytes(), original)

    def test_cli_summary_and_protection_survive_reopening(self):
        key = 'a' * 32
        zzz._exclusive(self.session.cli.lock, {'request_id': key})
        self.session.cli.record = dict(request_id=key, state='unknown', tasks={'邮件': 'success', '咖啡店': 'failed'})
        window = self.window()
        window.show_detail('zzz')
        self.assertEqual('暂无收尾记录', window.zzz_result.text())
        self.assertIn('执行保护中', window.page_states['zzz'].text())
        self.assertFalse(window.stop_button.isEnabled())  # 不接管重启前旧请求
        self.assertFalse(window.zzz_start.isEnabled())
        self.assertTrue(window.pages['zzz'].findChild(QPushButton, 'M9AHistory').isEnabled())
        self.assertFalse(window.start_button.isEnabled())
        self.assertFalse(window.m9a_start.isEnabled())

    def test_confirmed_cli_recovery_unblocks_other_games_but_keeps_daily_unknown(self):
        key = 'c' * 32
        daily = self.session.cli
        path = self.root/'zzz_settings.json'
        save_zzz_settings(self.root, self.root/'env/python.exe', path)
        zzz._exclusive(daily.lock, {'request_id': key})
        zzz._write(daily.store/'requests'/f'{key}.json', dict(
            request_id=key, state='unknown', error='缺少日志终态', pid=64584, created_ticks=10,
            command=[str(self.root/zzz_cli.EXE), *zzz_cli.ARGS], tasks={},
            game_close=dict(enabled=True, status='blocked', reason='保留游戏')))
        self.session.cli = zzz_cli.Daily(self.session.store)
        # 旧记录使用当时保存的绑定，存在保护时不能改绑。
        with self.assertRaisesRegex(ValueError, '受保护'):
            save_zzz_settings(self.root/'moved', self.root/'new/python.exe', path)
        window = self.window()
        window.show_detail('zzz')
        window.session.remote_busy = False
        window.m9a_session.profile = SimpleNamespace(start_blocker='', tasks=[], connection_note='', instance='default')
        window.update_controls()
        self.assertTrue(window.zzz_query.isEnabled())
        self.assertTrue(window.zzz_recover.isEnabled())
        self.assertFalse(window.start_button.isEnabled())
        self.assertFalse(window.m9a_start.isEnabled())
        with patch.object(window, 'detail_message', return_value=False) as confirm, patch(
                'games.zzz_cli.reopen_process', return_value=None) as observe, patch(
                'games.zzz_support.system_snapshot', return_value={'processes': [], 'listeners': []}):
            window.zzz_recover.click()
            self.wait()
            observe.assert_called_once()
            self.assertIn('无法追溯原 CLI', confirm.call_args.args[2])
        self.assertTrue(self.session.busy)
        self.assertFalse((daily.store/'recoveries').exists())
        with patch.object(window, 'detail_message') as confirm, patch(
                'games.zzz_cli.reopen_process', return_value=None), patch(
                'games.zzz_support.system_snapshot', return_value={'processes': [], 'listeners': [{'pid': 135}]}):
            window.zzz_recover.click()
            self.wait()
            confirm.assert_not_called()
        self.assertTrue(self.session.busy)
        self.assertIn('23001 监听 PID 135', self.session.message)
        self.session.observed_occupied = self.session.occupancy_unknown = True
        with patch.object(window, 'detail_message', return_value=True), patch(
                'games.zzz_cli.reopen_process', return_value=None), patch(
                'games.zzz_support.system_snapshot', return_value={'processes': [], 'listeners': []}):
            window.zzz_recover.click()
            self.wait()
        self.assertFalse(self.session.busy)
        self.assertFalse(self.session.occupancy_unknown)
        self.assertFalse(window.zzz_recover.isEnabled())
        self.assertTrue(window.start_button.isEnabled())
        self.assertTrue(window.m9a_start.isEnabled())
        self.assertEqual('结果未知', window.overview_results['zzz'][0].text())
        self.assertTrue(self.session.cli.record['session_ended'])
        self.assertIn('保留游戏', window.zzz_result.text())


    def test_cli_result_and_history_use_short_labels_without_changing_record(self):
        record = dict(request_id='e' * 32, state='success', session_ended=True,
                      tasks={'邮件': 'success', '咖啡店': 'failed', '体力刷本': 'skipped', '丽都城募': 'unknown'},
                      game_close=dict(enabled=True, status='blocked', reason='应用结果缺失'))
        path = self.session.cli.store / 'requests' / f'{record["request_id"]}.json'
        zzz._write(path, record)
        original = path.read_bytes()
        self.session.cli.record = record
        window = self.window()
        window.show_detail('zzz')
        window.show_zzz_history()
        history = window.findChild(QDialog, 'GameHistory')
        self.addCleanup(history.close)
        self.assertIn('执行结束', history.findChild(QComboBox).currentText())
        self.assertEqual('保留游戏 · 应用结果缺失', window.zzz_result.text())
        self.assertNotIn('咖啡店 · 失败', window.zzz_result.text())
        display = history.findChild(QPlainTextEdit).toPlainText()
        for label in ('日常 · 执行结束', '邮件 · 流程完成', '请求编号 · ' + record['request_id'],
                      '咖啡店 · 失败', '体力刷本 · 跳过', '丽都城募 · 未知', '游戏收尾 · 保留游戏 · 应用结果缺失'):
            self.assertIn(label, display)
        self.assertEqual(path.read_bytes(), original)

    def test_ended_cli_distinguishes_prior_occupancy_from_current_state(self):
        warning = '仍有执行占用或进程身份未核验：OneDragon-RuntimeLauncher.exe PID 14148'
        closing = dict(status='blocked', reason=warning)
        self.assertEqual(MainWindow.zzz_close_result(closing, brief=True), '保留游戏 · 执行占用或进程身份未核验')
        self.assertIn('PID 14148', MainWindow.zzz_close_result(closing))
        for field in ('error', 'occupancy_warning'):
            record = dict(session_ended=True, session_end_reason='原 CLI 已退出，未发现一条龙执行占用',
                          **{field: warning})
            rendered = MainWindow.zzz_cli_result(record, '执行结束', False)
            self.assertIn('原 CLI 已退出，未发现一条龙执行占用', rendered)
            self.assertIn('运行期间发现执行占用或未核验进程 · OneDragon-RuntimeLauncher.exe PID 14148', rendered)
            self.assertNotIn(warning, rendered)
            self.assertEqual(record[field], warning)
        live = MainWindow.zzz_cli_result(dict(session_wait='CLI 已退出，仍在复核执行占用 · ' + warning),
                                         '未知', True)
        self.assertIn(warning, live)
        self.assertIn('重复启动保护仍在', live)

    def test_restart_keeps_old_replay_and_new_skip_in_independent_history(self):
        upstream = self.root / 'upstream'
        logs = upstream / '.log'
        logs.mkdir(parents=True)
        old = closed_unknown_record(upstream)
        raw = prefix_with_launcher(upstream, old['pid']) + completed_apps(zzz_log.TASKS) + finish()
        (logs / 'log.txt.2026-11-12').write_text(raw, encoding='utf-8')
        path = zzz_cli.log_path(self.session.cli.store, old).with_suffix('.json')
        zzz._write(path, old)
        original = path.read_bytes()
        new = dict(old, request_id='b' * 32, state='success', tasks={'邮件': 'skipped'},
                   game_close=dict(enabled=True, status='blocked', reason='本次任务跳过'))
        new_path = zzz_cli.log_path(self.session.cli.store, new).with_suffix('.json')
        zzz._write(new_path, new)
        os.utime(path, (1_700_000_000, 1_700_000_000))
        self.session.shutdown()
        self.session = ZZZSession(store=self.root / 'http')
        self.addCleanup(self.session.shutdown)
        with patch('games.zzz_cli.launch_elevated') as launch, patch('games.game_window.check_target') as close:
            window = self.window()
            window.show_detail('zzz')
            current = window.zzz_result.text()
            self.assertEqual('保留游戏 · 本次任务跳过', current)
            self.assertNotIn('8 项流程完成', current)
            self.assertNotIn(current, window.log.toPlainText())
            window.show_zzz_history()
            history = window.findChild(QDialog, 'GameHistory')
            self.addCleanup(history.close)
            picker = history.findChild(QComboBox)
            self.assertIn('邮件 · 跳过', history.findChild(QPlainTextEdit).toPlainText())
            picker.setCurrentIndex(1)
            self.assertIn('执行结束', picker.currentText())
            display = history.findChild(QPlainTextEdit).toPlainText()
            self.assertIn('上游任务结果 · 事后从原始日志恢复', display)
            self.assertIn('当时的游戏关闭 · 保留游戏 · 当时未取得正常终态', display)
            self.assertIn('一条龙 PID · 42064', display)
            self.assertIn('上游日志摘录', display)
            for name in zzz_log.TASKS.values():
                self.assertIn(f'{name} · 流程完成', display)
            self.assertEqual(self.session.cli.record, new)
            self.assertFalse(self.session.cli.protected)
            self.assertEqual(path.read_bytes(), original)
            launch.assert_not_called()
            close.assert_not_called()

    def test_latest_result_after_restart_keeps_new_failure_and_resets_at_four(self):
        now = datetime.fromisoformat('2026-11-12T16:00:00+08:00')
        for key, minutes, tasks in (('f' * 32, 5, {'邮件': 'success'}),
                                    ('b' * 32, 2, {'邮件': 'failed'})):
            started = (now - timedelta(minutes=minutes)).isoformat()
            record = dict(request_id=key, state='success', session_ended=True, tasks=tasks,
                          command=[str(self.root / zzz_cli.EXE), *zzz_cli.ARGS],
                          requested_at=started, started_at=started, ended_at=now.isoformat(),
                          game_close=dict(status='blocked', reason='本次保留'))
            path = zzz_cli.log_path(self.session.cli.store, record).with_suffix('.json')
            zzz._write(path, record)
            os.utime(path, (1_700_000_000 + ord(key[0]),) * 2)
        self.session.shutdown()
        self.session = ZZZSession(store=self.root / 'http')
        self.addCleanup(self.session.shutdown)
        with patch('ui.window.datetime', wraps=datetime) as clock, patch('games.game_window.check_target') as close:
            clock.now.return_value = now
            window = self.window()
            window.saved['zzz']['root'] = str(self.root)
            window.show_detail('zzz')
            self.assertEqual(window.overview_results['zzz'][1].text(), '执行失败')
            detail = window.today_results['zzz'][1]
            self.assertIn('邮件', detail.toolTip())
            self.assertEqual(window.zzz_result.text(), '保留游戏 · 本次保留')
            clock.now.return_value = datetime.fromisoformat('2026-11-13T04:00:00+08:00')
            window.zzz_game_day_timer.timeout.emit()
            self.assertEqual(window.overview_results['zzz'][1].text(), '未执行')
            self.assertFalse(self.session.cli.protected)
            close.assert_not_called()

    def test_service_guard_does_not_disable_diagnostics(self):
        zzz._exclusive(self.session.store/'service.lock', {'owner':'unknown'})
        window=self.window()
        window.show_detail('zzz')
        window.update_controls()
        self.assertFalse(self.session.busy)
        self.assertTrue(window.zzz_query.isEnabled())
        self.assertTrue(window.pages['zzz'].findChild(QPushButton, 'M9AHistory').isEnabled())
        self.assertFalse(window.zzz_start.isEnabled())


    def test_query_failure_retains_protection_and_diagnostics(self):
        window = self.window()
        self.session.execution_protected = True
        with patch('ui.zzz_session.zzz.inspect_occupancy', side_effect=zzz.AdapterError('身份不可读')):
            self.session.poll()
            self.wait()
        self.assertTrue(self.session.busy)
        self.assertTrue(self.session.occupancy_unknown)
        self.assertFalse(self.session.pending)
        self.assertIn('身份不可读', self.session.message)
        self.assertTrue(window.zzz_query.isEnabled())
        self.assertTrue(window.pages['zzz'].findChild(QPushButton, 'M9AHistory').isEnabled())
        with patch('ui.zzz_session.zzz.inspect_occupancy', return_value=dict(
                service_guard=False, request_guard=False, occupied=False, message='空闲')):
            self.session.poll()
            self.wait()
        self.assertTrue(self.session.busy)  # 查询空闲也不解除既有执行保护。

    def test_observed_process_is_not_a_permanent_request_guard(self):
        window = self.window()
        result = dict(service_guard=False, request_guard=False, occupied=True, message='PID 135')
        with patch('ui.zzz_session.zzz.inspect_occupancy', return_value=result):
            self.session.poll()
            self.wait()
        self.assertTrue(self.session.busy)
        self.assertFalse(window.zzz_start.isEnabled())
        with patch('ui.zzz_session.zzz.inspect_occupancy', side_effect=zzz.AdapterError('查询失败')):
            self.session.poll()
            self.wait()
        self.assertTrue(self.session.busy)
        result.update(occupied=False, message='未发现已知占用')
        with patch('ui.zzz_session.zzz.inspect_occupancy', return_value=result):
            self.session.poll()
            self.wait()
        self.assertFalse(self.session.busy)
        self.assertTrue(window.zzz_start.isEnabled())
        self.assertFalse(self.session.cli.protected)

    def test_archived_service_diagnostics_survive_without_lifecycle_manager(self):
        log = self.session.store / 'service-old.log'
        log.parent.mkdir(parents=True)
        log.write_text('original service output', encoding='utf-8')
        path = self.session.store / 'service.json'
        zzz._write(path, dict(owner='old', state='error', log_path=str(log)))
        original = path.read_bytes()
        window = self.window()
        window.show_zzz_history()
        dialog = window.findChild(QDialog, 'GameHistory')
        self.addCleanup(dialog.close)
        self.assertIn('非当前状态', dialog.findChild(QComboBox).currentText())
        self.assertIn('original service output', dialog.findChild(QPlainTextEdit).toPlainText())
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(self.session.busy)
        self.assertTrue(self.session.can_start)

    def test_legacy_history_without_lock_is_read_only_and_blocks_if_unreleased(self):
        key = 'd' * 32
        path = self.session.store / 'requests' / (key + '.json')
        zzz._write(path, dict(request_id=key, state='success', protected=True,
                              response={'raw': 'legacy evidence'}))
        original = path.read_bytes()
        window = self.window()
        window.show_detail('zzz')
        self.assertTrue(self.session.busy)
        self.assertFalse(window.zzz_start.isEnabled())
        window.show_zzz_history()
        dialog = window.findChild(QDialog, 'GameHistory')
        self.addCleanup(dialog.close)
        self.assertIn('HTTP', dialog.findChild(QComboBox).currentText())
        self.assertIn('legacy evidence', dialog.findChild(QPlainTextEdit).toPlainText())
        self.assertEqual(original, path.read_bytes())


if __name__=='__main__':
    unittest.main()
