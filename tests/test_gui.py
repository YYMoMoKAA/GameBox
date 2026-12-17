"""Qt 离线测试，所有 CLI 进程入口被禁止或 mock。"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from config import load_settings, save_settings
from games.starrail import CommandResult
from ui.session import Session
from ui.data import read_snapshot, read_history
from ui.theme import apply_theme
from ui.window import MainWindow

APP = QApplication.instance() or QApplication([])
ID = '20300101-100000-0001'


def status(active=None, *, admin=False):
    return CommandResult((), 0, data={'schema': 1, 'active_run': active, 'recent_runs': [],
        'first_run_completed': True, 'game_path_exists': True, 'is_admin': admin})


def snapshot(terminal=False, worker='alive', state=None):
    return dict(run_id=ID, state=state or ('upstream_success' if terminal else 'running'),
        terminal=terminal, worker=worker, error='', goal='待人工确认', exit_code=0 if terminal else None,
        ended_at=None, task='routine', log='mock log')


class GuiTests(unittest.TestCase):
    def test_close_observer_confirm_preserves_running_session(self):
        apply_theme(APP)
        window = MainWindow(settings_path=self.root/'settings.json', session=self.session)
        self.wait()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.upstream_pool.shutdown)
        self.addCleanup(window.sequence.shutdown)
        self.addCleanup(window.m9a_session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.session.busy = True
        self.session.run_id = ID
        self.session.timer.start()
        run_dialog = QMessageBox.exec

        def close_with(interact):
            def exec_dialog(dialog):
                accept = dialog.button(QMessageBox.StandardButton.Yes)
                cancel = dialog.button(QMessageBox.StandardButton.No)
                self.assertEqual(dialog.windowTitle(), '关闭观察窗口？')
                self.assertEqual(dialog.text(), '任务可能仍在运行。关闭窗口不会发送停止指令。')
                self.assertEqual((accept.text(), cancel.text()), ('仅关闭窗口', '取消'))
                self.assertFalse(accept.property('dialogPrimary'))
                self.assertTrue(cancel.property('dialogPrimary'))
                self.assertIs(dialog.defaultButton(), cancel)
                self.assertIs(dialog.escapeButton(), cancel)
                self.assertFalse(dialog.iconPixmap().isNull())
                dialog.show()
                image = dialog.grab().toImage()
                self.assertEqual(image.pixelColor(3, image.height() // 2).name(), '#202e3d')
                QTimer.singleShot(0, lambda: interact(dialog, accept, cancel))
                return run_dialog(dialog)

            event = QCloseEvent()
            with patch.object(QMessageBox, 'exec', exec_dialog):
                window.closeEvent(event)
            return event.isAccepted()

        with patch.object(self.session, 'stop') as stop, patch('ui.session.sr.request_control') as control:
            for interact in (
                    lambda dialog, accept, cancel: cancel.click(),
                    lambda dialog, accept, cancel: QTest.keyClick(dialog, Qt.Key.Key_Escape),
                    lambda dialog, accept, cancel: QTest.keyClick(dialog, Qt.Key.Key_Return)):
                self.assertFalse(close_with(interact))
                self.assertFalse(self.session.closed)
                self.assertTrue(self.session.timer.isActive())
            self.assertTrue(close_with(lambda dialog, accept, cancel: accept.click()))
            self.assertTrue(self.session.closed)
            self.assertFalse(self.session.timer.isActive())
            self.assertTrue(self.session.busy)
            self.assertEqual(self.session.run_id, ID)
            stop.assert_not_called()
            control.assert_not_called()

    def test_game_close_defaults_on_without_rewriting_legacy_config(self):
        path = self.root/'settings.json'
        raw = json.dumps(dict(cli='fixture', task='daily', close_game=False))
        path.write_text(raw, encoding='utf-8')
        window = MainWindow(settings_path=path, session=self.session)
        self.addCleanup(window.m9a_session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.addCleanup(window.deleteLater)
        self.assertTrue(window.saved['starrail']['close_game'])
        self.assertEqual(window.saved['starrail']['task'], 'routine')
        self.assertFalse(hasattr(window, 'starrail_close'))
        self.assertEqual(path.read_text(encoding='utf-8'), raw)

    def test_game_close_poll_is_background_and_result_is_independent(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        self.session.game_close = dict(enabled=True,status='waiting',reason='等待')
        ticks=[]
        timer=QTimer()
        timer.timeout.connect(lambda:ticks.append(1))
        timer.start(5)
        def finish(cli,run_id,snapshot,context,**kwargs):
            time.sleep(.1)
            return dict(context,status='closed',reason='原游戏进程已退出',attempted=True)
        with patch('ui.session.read_snapshot',return_value=snapshot(True,'exited')), patch(
                'ui.session.starrail_close.follow',side_effect=finish), patch('ui.session.save_game_close'):
            self.session.poll()
            self.assertTrue(self.session.busy)
            self.wait()
        timer.stop()
        self.assertGreater(len(ticks),2)
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.last_result['state'],'upstream_success')
        self.assertEqual(self.session.last_result['goal'],'待人工确认')
        self.assertIn('原游戏进程已退出',self.session.message)

    def test_missing_run_record_keeps_live_today_scope_without_archiving_it(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        self.session.game_close = dict(enabled=False, status='disabled')
        scope = dict(account='account-a', day='2026-11-11', refresh_hour=4, utc_offset='+0800')
        self.session.summary_scope = scope
        missing = dict(snapshot(False, 'unknown', 'unknown'), task=None)
        with patch('ui.session.read_snapshot', side_effect=lambda *args: dict(missing)), patch(
                'ui.session.read_summary_scope', side_effect=[scope, dict(scope, account='account-b')]), patch(
                'ui.session.save_game_close') as save:
            self.session.poll()
            self.wait()
            self.assertEqual(self.session.last_result['summary_scope'], scope)
            self.assertNotIn('summary_scope', save.call_args.args[2])
            self.session.poll()
            self.wait()
            self.assertNotIn('summary_scope', self.session.last_result)
        self.assertIsNone(self.session.summary_scope)
        self.assertEqual(self.session.last_result['state'], 'unknown')

    def test_final_poll_saves_run_scope_before_closing(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        self.session.game_close = dict(enabled=True, status='waiting', reason='等待')
        scope = dict(account='account-a', day='2026-11-11', refresh_hour=4, utc_offset='+0800')
        self.session.summary_scope = scope
        current = dict(snapshot(True, 'exited'), daily_state='upstream_success')
        calls = []
        def finish(cli, run_id, received, context, **kwargs):
            calls.append('close')
            self.assertEqual(received['summary_scope'], scope)
            self.assertEqual(received['daily_state'], 'upstream_success')
            return context
        with patch('ui.session.read_snapshot', return_value=current), patch(
                'ui.session.read_summary_scope', return_value=scope), patch(
                'ui.session.confirm_summary_scope', return_value=scope), patch(
                'ui.session.starrail_close.follow', side_effect=finish), patch(
                'ui.session.save_game_close', side_effect=lambda *args: calls.append('save')):
            self.session.poll()
            self.wait()
        self.assertEqual(calls, ['save', 'close', 'save'])
        self.assertEqual(self.session.last_result['daily_state'], 'upstream_success')

    def setUp(self):
        for method in ('run', 'Popen'):
            blocker = patch(f'games.starrail.subprocess.{method}', side_effect=AssertionError('真实 CLI 禁止执行'))
            blocker.start()
            self.addCleanup(blocker.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        archive = patch('ui.data.ARCHIVE_ROOT', self.root/'archive')
        archive.start()
        self.addCleanup(archive.stop)
        self.session = Session()
        self.addCleanup(self.session.shutdown)
        for name, value in [('read_snapshot', snapshot()), ('read_history', []), ('has_active_worker', False)]:
            patcher = patch('ui.session.' + name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def wait(self):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            APP.processEvents()
            if not self.session.pending:
                APP.processEvents()  # 启动/停止回执可能排入一次立即轮询。
                if not self.session.pending:
                    return
            time.sleep(.005)
        self.fail('后台调用未在预期时间完成')

    def test_config_roundtrip_and_invalid_config(self):
        path = self.root / 'settings.json'
        save_settings('C:/fixture/m7a.exe', path=path)
        self.assertEqual(load_settings(path)['cli'], 'C:/fixture/m7a.exe')
        self.assertEqual(load_settings(path)['task'], 'routine')
        path.write_text('[]', encoding='utf-8')
        with self.assertRaises(ValueError):
            load_settings(path)

    def test_legacy_daily_settings_migrate_without_overwriting_file(self):
        path = self.root / 'settings.json'
        self.assertEqual(load_settings(path)['task'], 'routine')
        original = json.dumps(dict(cli='C:/custom/m7a.exe', task='daily'))
        path.write_text(original, encoding='utf-8')
        settings = load_settings(path)
        self.assertEqual(settings, dict(cli='C:/custom/m7a.exe', task='routine', close_game=True))
        self.assertEqual(path.read_text(encoding='utf-8'), original)
        save_settings(settings['cli'], settings['task'], path=path)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['task'], 'routine')
        with self.assertRaises(ValueError):
            save_settings(settings['cli'], 'daily', path=path)

    def test_background_query_keeps_qt_events_running(self):
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        def slow(_):
            time.sleep(.15)
            return status()
        with patch('ui.session.sr.query_status', side_effect=slow):
            self.session.query('fixture')
            self.wait()
        timer.stop()
        self.assertGreater(len(ticks), 2)
        self.assertFalse(self.session.remote_busy)

    def test_start_poll_and_duplicate_guard(self):
        self.session.remote_busy = False
        with patch('ui.session.sr.query_status', return_value=status()), patch(
                'ui.session.sr.start_task', return_value=CommandResult((), 0, data={'run_id': ID})) as start:
            self.assertTrue(self.session.start('fixture'))
            self.assertFalse(self.session.start('fixture'))
            self.wait()
            start.assert_called_once_with('fixture', 'routine', already_admin=False)
        self.assertEqual(self.session.run_id, ID)
        self.assertTrue(self.session.busy)
        with patch('ui.session.read_snapshot', return_value=snapshot(True, 'exited')):
            self.session.poll()
            self.wait()
        self.assertFalse(self.session.busy)

    def test_admin_launch_stop_and_history_use_same_run_id(self):
        self.session.remote_busy = False
        entry = Mock()
        launch = CommandResult((), None, data={'run_id': ID}, process=entry)
        with patch('ui.session.sr.query_status', return_value=status(admin=True)), patch(
                'ui.session.sr.start_task', return_value=launch) as start:
            self.assertTrue(self.session.start('fixture', close_game=False))
            self.wait()
            start.assert_called_once_with('fixture', 'routine', already_admin=True)
        self.assertEqual(self.session.run_id, ID)
        self.assertTrue(self.session.busy)
        self.assertFalse(self.session.start('fixture'))
        ack = CommandResult((), 0, data=dict(run_id=ID, action='stop', acknowledged=True))
        with patch('ui.session.sr.request_control', return_value=ack) as control:
            self.assertTrue(self.session.stop())
            self.wait()
            control.assert_called_once_with('fixture', ID, 'stop')
        self.assertTrue(self.session.stop_acknowledged)
        self.assertTrue(self.session.busy)
        final = dict(snapshot(True, 'exited', 'stopped'), exit_code=6)
        histories = []
        self.session.history_ready.connect(histories.append)
        with patch('ui.session.read_snapshot', return_value=final) as read, patch(
                'ui.session.read_history', return_value=[final]):
            self.assertTrue(self.session.poll())
            self.wait()
            read.assert_called_once_with('fixture', ID)
        self.assertFalse(self.session.busy)
        self.assertIsNone(self.session.entry_process)
        self.assertEqual(self.session.last_result['state'], 'stopped')
        self.assertEqual(histories[-1][0]['run_id'], ID)
        self.assertEqual(entry.mock_calls, [])

    def test_admin_entry_exits_without_record_and_remains_protected(self):
        self.session.remote_busy = False
        entry = Mock()
        entry.poll.return_value = 0
        launch = CommandResult((), None, data={'run_id': ID}, process=entry)
        with patch('ui.session.sr.query_status', return_value=status(admin=True)), patch(
                'ui.session.sr.start_task', return_value=launch), patch(
                'ui.session.read_snapshot', return_value=snapshot(False, 'unknown', 'unknown')):
            self.assertTrue(self.session.start('fixture'))
            self.wait()
        self.assertEqual(self.session.phase, 'unknown')
        self.assertIn('启动进程已退出（0）', self.session.message)
        self.assertTrue(self.session.busy)
        self.assertFalse(self.session.start('fixture'))
        entry.poll.assert_called()

    def test_missing_privilege_status_does_not_submit_task(self):
        self.session.remote_busy = False
        check = status()
        del check.data['is_admin']
        with patch('ui.session.sr.query_status', return_value=check), patch('ui.session.sr.start_task') as start:
            self.assertTrue(self.session.start('fixture'))
            self.wait()
            start.assert_not_called()
        self.assertFalse(self.session.busy)
        self.assertTrue(self.session.remote_busy)
        self.assertIn('权限信息', self.session.message)

    def test_remote_active_blocks_start_without_taking_control(self):
        self.session.remote_busy = False
        with patch('ui.session.sr.query_status', return_value=status({'run_id': ID})), patch('ui.session.sr.start_task') as start:
            self.session.start('fixture')
            self.wait()
        start.assert_not_called()
        self.assertFalse(self.session.busy)
        self.assertTrue(self.session.remote_busy)
        self.assertIsNone(self.session.run_id)

    def test_query_error_blocks_start_and_retains_reason(self):
        with patch('ui.session.sr.query_status', return_value=CommandResult((), 1, error='registry denied')):
            self.session.query('fixture')
            self.wait()
        self.assertTrue(self.session.remote_busy)
        self.assertIn('registry denied', self.session.message)
        self.assertFalse(self.session.start('fixture'))
        self.session.remote_busy = False
        with patch('ui.session.sr.query_status', side_effect=OSError('failed to read')):
            self.session.query('fixture')
            self.wait()
        self.assertTrue(self.session.remote_busy)

    def test_terminal_refresh_requires_idle_before_reenabling_start(self):
        window = MainWindow(settings_path=self.root/'settings.json', session=self.session)
        self.addCleanup(window.m9a_session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.addCleanup(window.deleteLater)
        APP.processEvents()
        self.wait()
        final = dict(snapshot(True, 'exited'), game_close=dict(reason='已确认游戏退出'))
        for reply, active_worker, enabled, note in (
                (status(), False, True, '上游空闲'),
                (status({'run_id': 'other'}), False, False, '有活动任务'),
                (status(), True, False, '尚在运行'),
                (CommandResult((), 1, error='权限不足'), False, False, '权限不足')):
            with self.subTest(note=note), patch('ui.session.read_snapshot', return_value=final), patch(
                    'ui.session.sr.query_status', return_value=reply) as query, patch(
                    'ui.session.has_active_worker', return_value=active_worker):
                self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
                self.session.poll()
                self.wait()
                query.assert_called_once_with('fixture')
                self.assertFalse(self.session.busy)
                self.assertTrue(window.start_button.isEnabled())  # 点击重做前检，不直接放行
                self.assertEqual(self.session.remote_busy, not enabled)
                if not enabled:
                    self.assertFalse(self.session.start('fixture'))
                self.assertTrue(window.query_button.isEnabled())
                self.assertIn(note, self.session.message)
                self.assertIn('已确认游戏退出', self.session.message)
                self.assertEqual(self.session.last_result, final)

    def test_uncertain_start_does_not_allow_retry(self):
        self.session.remote_busy = False
        with patch('ui.session.sr.query_status', return_value=status()), patch(
                'ui.session.sr.start_task', return_value=CommandResult((), None, error='timeout')):
            self.session.start('fixture')
            self.wait()
        self.assertTrue(self.session.busy)
        self.assertIsNone(self.session.run_id)
        self.assertIn('未知', self.session.message)
        self.assertFalse(self.session.start('fixture'))

    def test_stop_ack_keeps_tracking_exact_id(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        response = CommandResult((), 0, data={'run_id': ID, 'action': 'stop', 'acknowledged': True, 'state': 'stopping'})
        with patch('ui.session.sr.request_control', return_value=response) as control:
            self.session.stop()
            self.wait()
            control.assert_called_once_with('fixture', ID, 'stop')
        self.assertTrue(self.session.busy)
        self.assertIn('等待实际终态', self.session.message)
        self.assertNotIn('已停止', self.session.message)

    def test_stop_waits_for_record_and_worker_then_refreshes_history(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        response = CommandResult((), 0, data=dict(run_id=ID, action='stop', acknowledged=True))
        with patch('ui.session.sr.request_control', return_value=response):
            self.session.stop()
            self.wait()
        self.assertEqual(self.session.phase, 'stopping')
        self.assertTrue(self.session.busy)
        self.assertFalse(self.session.can_stop)
        self.assertFalse(self.session.start('fixture'))
        final = snapshot(True, 'exited', 'stopped')
        final['exit_code'] = 6
        histories = []
        self.session.history_ready.connect(histories.append)
        for data in [snapshot(False, 'unknown', 'unknown'), snapshot(True, 'alive', 'stopped'), final]:
            with patch('ui.session.read_snapshot', return_value=data), patch('ui.session.read_history', return_value=[final]):
                self.session.poll()
                self.wait()
            if data is not final:
                self.assertTrue(self.session.busy)
        self.assertFalse(self.session.busy)
        self.assertEqual(self.session.phase, 'finished')
        self.assertIn('已停止', self.session.message)
        self.assertEqual(histories[-1][0]['run_id'], ID)

    def test_failed_stop_keeps_truth_and_poll_can_recover(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        for response in [CommandResult((), 1, error='control denied'), CommandResult((), None, error='timeout')]:
            with patch('ui.session.sr.request_control', return_value=response):
                self.session.stop()
                self.wait()
            self.assertTrue(self.session.busy)
            self.assertFalse(self.session.stop_acknowledged)
            self.assertIn('未确认', self.session.message)
        with patch('ui.session.read_snapshot', side_effect=OSError('record missing')):
            self.session.poll()
            self.wait()
        self.assertEqual(self.session.phase, 'unknown')
        self.assertTrue(self.session.busy)
        with patch('ui.session.read_snapshot', return_value=snapshot(True, 'exited')):
            self.session.poll()
            self.wait()
        self.assertFalse(self.session.busy)
        self.assertIn('上游报告成功', self.session.message)  # 自然结束不能伪报为已停止。

    def test_uac_cancel_releases_but_requires_new_query(self):
        self.session.remote_busy = False
        response = CommandResult((), 5, data=dict(run_id=ID, status='not_started'), error='UAC cancelled')
        with patch('ui.session.sr.query_status', return_value=status()), patch('ui.session.sr.start_task', return_value=response):
            self.session.start('fixture')
            self.wait()
        self.assertFalse(self.session.busy)
        self.assertTrue(self.session.remote_busy)
        self.assertEqual(self.session.phase, 'idle')
        self.assertIn('UAC', self.session.message)

    def test_preflight_exception_and_bad_path_are_known_not_started(self):
        for where, error in [('query_status', OSError('registry unavailable')), ('start_task', FileNotFoundError('missing CLI'))]:
            self.session.remote_busy = False
            with patch('ui.session.sr.query_status', return_value=status()), patch('ui.session.sr.' + where, side_effect=error):
                self.session.start('fixture')
                self.wait()
            self.assertFalse(self.session.busy)
            self.assertTrue(self.session.not_launched)
            self.assertIn(str(error), self.session.message)
            self.assertTrue(self.session.remote_busy)

    def test_running_phase_and_late_foreign_record_not_adopted(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        values = []
        self.session.snapshot_ready.connect(values.append)
        with patch('ui.session.read_snapshot', return_value=snapshot()):
            self.session.poll()
            self.wait()
        self.assertEqual(self.session.phase, 'running')
        foreign = dict(snapshot(True, 'exited'), run_id='20300101-100000-0002')
        with patch('ui.session.read_snapshot', return_value=foreign):
            self.session.poll()
            self.wait()
        self.assertTrue(self.session.busy)
        self.assertEqual(self.session.phase, 'unknown')
        self.assertEqual(values[-1]['run_id'], ID)

    def test_daily_cannot_be_started_or_adopted_as_current_routine(self):
        self.session.remote_busy = False
        with patch('ui.session.sr.start_task') as start:
            self.assertFalse(self.session.start('fixture', 'daily'))
            start.assert_not_called()
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        old = dict(snapshot(True, 'exited'), task='daily')
        with patch('ui.session.read_snapshot', return_value=old):
            self.session.poll()
            self.wait()
        self.assertTrue(self.session.busy)
        self.assertEqual(self.session.last_result['state'], 'unknown')
        self.assertIn('routine', self.session.last_result['error'])

    def test_qt_responsive_after_terminal(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        with patch('ui.session.read_snapshot', return_value=snapshot(True, 'exited')):
            self.session.poll()
            self.wait()
        ticks = []
        QTimer.singleShot(0, lambda: ticks.append(True))
        APP.processEvents()
        self.assertEqual(ticks, [True])

    def test_terminal_record_waits_for_worker_and_missing_stays_unknown(self):
        self.session.cli, self.session.run_id, self.session.busy = 'fixture', ID, True
        for value in [snapshot(False, 'unknown', 'unknown'), snapshot(True, 'alive')]:
            with patch('ui.session.read_snapshot', return_value=value):
                self.session.poll()
                self.wait()
            self.assertTrue(self.session.busy)

    def test_inspection_mode_never_launches_or_controls(self):
        self.session.allow_execution = False
        self.session.remote_busy = False
        self.assertFalse(self.session.start('fixture'))
        self.session.busy, self.session.run_id = True, ID
        self.assertFalse(self.session.stop())

    def test_history_negative_evidence_separate_from_upstream_success(self):
        cli = self.root / 'm7a.exe'
        for name in ['m7a.exe', 'config.yaml', 'assets/config/version.txt']:
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('', encoding='utf-8')
        runs = self.root / 'logs/runs'
        runs.mkdir(parents=True)
        (runs / f'{ID}.json').write_text(json.dumps(dict(schema=1, run_id=ID, status='success',
            task='daily', version='v2026.11.20', exit_code=0, ended_at='2026-11-04T12:54:15+08:00')), encoding='utf-8')
        (runs / f'{ID}.log').write_text('| 开始领取奖励 |\n2026-11-20 18:02:49,971 | INFO | 每日实训活跃度 300/500\n2026-11-20 18:03:01,365 | ERROR | 每日实训未完成\npassword=private\n', encoding='utf-8')
        data = read_snapshot(cli, ID)
        self.assertEqual(data['state'], 'upstream_success')
        self.assertEqual(data['daily_state'], 'failed')
        self.assertIn('每日实训', data['daily_reason'])
        self.assertIn('300/500', data['log'])
        self.assertNotIn('private', data['log'])
        self.assertEqual(data['task'], 'daily')
        self.assertEqual(read_history(cli)[0]['task'], 'daily')
        (runs / f'{ID}.json').unlink()
        self.assertEqual(read_snapshot(cli, ID)['state'], 'upstream_success')
        (runs / f'{ID}.json').write_text('{broken', encoding='utf-8')
        self.assertEqual(read_snapshot(cli, ID)['state'], 'unknown')

    def test_gui_legacy_config_starts_actual_routine_command_offline(self):
        cli = self.root / 'm7a.exe'
        for name in ['m7a.exe', 'March7th Assistant.exe', 'config.yaml', 'assets/config/version.txt']:
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('', encoding='utf-8')
        path = self.root / 'settings.json'
        path.write_text(json.dumps(dict(cli=str(cli), task='daily')), encoding='utf-8')
        window = MainWindow(session=self.session, settings_path=path)
        self.addCleanup(window.deleteLater)
        self.wait()  # 仅 mock 历史读取，不能与启动争用后台调用。
        self.session.remote_busy = False
        self.assertFalse(hasattr(window, 'task_picker'))
        self.assertEqual(window.saved['starrail']['task'], 'routine')
        self.assertEqual(window.start_button.text(), '启动日常')
        response = subprocess.CompletedProcess([], 0, json.dumps(dict(run_id=ID)).encode(), b'')
        with patch('ui.window.QMessageBox.question') as confirm, patch(
                'ui.session.sr.query_status', return_value=status()), patch(
                'games.starrail.subprocess.run', return_value=response) as process:
            window.start_task()
            self.wait()
            self.assertEqual(process.call_args.args[0], [str(cli.resolve()), 'routine',
                '--after-finish', 'None', '--non-interactive', '--detach', '--json'])
            self.assertEqual(process.call_args.kwargs['cwd'], self.root)
            process.assert_called_once()
            confirm.assert_not_called()
        self.assertEqual(self.session.run_id, ID)
        self.assertEqual(self.session.phase, 'running')
        self.assertFalse(window.start_button.isEnabled())
        self.session.busy = False
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['task'], 'daily')

    def test_three_pages_and_disabled_controls(self):
        session = Session(allow_execution=False)
        with patch('ui.session.read_history', return_value=[]):
            window = MainWindow(inspect=True, session=session, settings_path=self.root/'settings.json')
            window.show()
            APP.processEvents()
            for game in ['1999', 'starrail', 'zzz']:
                window.show_detail(game)
                self.assertIs(window.stack.currentWidget(), window.pages[game])
            self.assertFalse(window.start_button.isEnabled())
            self.assertFalse(window.stop_button.isEnabled())
            self.assertFalse(hasattr(window, 'pause_button'))
            with patch('ui.window.read_summary_scope', return_value=None):
                window.show_snapshot(snapshot(True, 'exited'))
            self.assertIn('上游报告成功', window.result_labels['upstream'].text())
            self.assertEqual(window.today_results['starrail'][0].text(), '结果未知')
            session.status = status().data
            session.remote_busy = True
            window.update_controls()
            self.assertIn('需重新查询', window.status_note.text())
            self.assertNotIn('有活动任务', window.status_note.text())
            # 退出不触发运行或停止；待历史读取结束。
            self.session = session
            self.wait()
            window.close()


if __name__ == '__main__':
    unittest.main()
