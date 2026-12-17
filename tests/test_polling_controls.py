"""用真实Qt定时器持续运行，所有游戏/服务调用均mock。"""
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
from PySide6.QtWidgets import QPushButton
import test_zzz_gui as fixtures
from games.starrail import CommandResult

APP = fixtures.APP


class PollingControlsTests(unittest.TestCase):
    setUp = fixtures.ZZZGuiTests.setUp
    window = fixtures.ZZZGuiTests.window
    wait = fixtures.ZZZGuiTests.wait

    def drain(self, seconds, sample=lambda: None):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            APP.processEvents()
            sample()
            time.sleep(.002)

    def ready_window(self):
        window=self.window()
        window.show_detail('starrail')
        self.drain(.05)
        window.session.remote_busy=False
        window.m9a_session.profile=SimpleNamespace(start_blocker='',tasks=[],connection_note='',instance='default')
        window.update_controls()
        return window

    def test_continuous_observation_and_errors_do_not_flicker_buttons(self):
        window=self.ready_window()
        calls=[]
        active=[]
        fixtures.zzz._exclusive(self.session.store/'service.lock', {'owner':'fixture'})
        def observe():
            self.assertFalse(active)  # 同一会话只允许一个后台读取。
            active.append(1)
            calls.append(1)
            time.sleep(.025)
            active.pop()
            if len(calls)%2:
                raise RuntimeError('mock read failure')
            return dict(service_guard=True, request_guard=False, occupied=False, message='旧服务保护保留')
        buttons=[window.start_button,window.m9a_start,
                 window.query_button,window.pages['starrail'].findChild(QPushButton, 'M9AHistory'),window.zzz_query]
        samples=[]
        completions=[]
        self.session.changed.connect(lambda:completions.append(self.session.pending))
        with patch('ui.zzz_session.zzz.inspect_occupancy',side_effect=lambda _: observe()):
            self.session.timer.setInterval(12)
            self.session.timer.start()
            self.drain(1.2,lambda:samples.append(tuple(b.isEnabled() for b in buttons)))
            self.session.timer.stop()
            self.wait()
        self.assertGreater(len(calls),10)
        self.assertGreater(len(samples),100)
        self.assertEqual({sample[:-1] for sample in samples}, {(True,) * (len(buttons) - 1)})
        self.assertIn(False, {sample[-1] for sample in samples})
        self.assertEqual(completions.count(False),len(calls))
        self.assertFalse(window.zzz_start.isEnabled())
        self.assertFalse(self.session.busy)

    def test_true_execution_protection_blocks_danger_but_not_diagnostics(self):
        window=self.ready_window()
        self.session.execution_protected=True
        window.update_controls()
        self.assertFalse(window.start_button.isEnabled())
        self.assertFalse(window.m9a_start.isEnabled())
        self.assertTrue(window.query_button.isEnabled())
        self.assertTrue(window.pages['starrail'].findChild(QPushButton, 'M9AHistory').isEnabled())
        self.assertTrue(window.zzz_query.isEnabled())
        self.assertTrue(window.m9a_query.isHidden())

    def test_old_revision_and_duplicate_completion_do_not_replace_new_state(self):
        window=self.ready_window()
        session=window.session
        with patch('ui.session.sr.query_status',side_effect=lambda _: (time.sleep(.06) or CommandResult((),0,data={'active_run':None,'version':'old'}))):
            session.query('old-path')
            token, revision=session._job_id,session.revision
            session.revision += 1
            session.remote_busy = True
            self.drain(.15)
        self.assertIsNone(session.status)
        self.assertTrue(session.remote_busy)
        session.status={'version':'new'}
        session._receive(token,revision,'query',CommandResult((),0,data={'version':'old'}),None)
        self.assertEqual(session.status,{'version':'new'})

    def test_stop_during_poll_is_queued_once_for_exact_run(self):
        window=self.ready_window()
        session=window.session
        session.busy=True
        session.run_id='20300101-100000-0001'
        session.cli='fixture'
        snapshot=dict(run_id=session.run_id,task='routine',terminal=False,state='running',worker='alive',
                      goal='未确认',log='',error=None,exit_code=None)
        with patch('ui.session.read_snapshot',side_effect=lambda *_:(time.sleep(.08) or snapshot)), patch(
                'ui.session.sr.request_control',return_value=CommandResult((),0,data={'acknowledged':True,'run_id':session.run_id,'action':'stop'})) as stop:
            session.poll()
            window.update_controls()
            self.assertTrue(session.can_stop)
            self.assertTrue(session.stop())
            self.assertFalse(session.stop())
            self.drain(.2)
            session.timer.stop()
            self.drain(.12)
            stop.assert_called_once_with('fixture',session.run_id,'stop')
            self.assertTrue(session.busy)  # 回执不释放保护。

    def test_all_sessions_ignore_old_revision_and_duplicate_signal(self):
        window=self.ready_window()
        for session in (window.session,window.m9a_session,self.session):
            with self.subTest(session=type(session).__name__):
                session._submit('obsolete',lambda:(time.sleep(.025) or None))
                token,revision=session._job_id,session.revision
                session.revision+=1
                session.message='newer state'
                self.drain(.08)
                self.assertFalse(session.pending)
                self.assertEqual(session.message,'newer state')
                session._receive(token,revision,'obsolete',None,'late failure')
                self.assertEqual(session.message,'newer state')

    def test_natural_finish_restores_controls_and_cancels_queued_stop(self):
        import test_gui as srfixtures
        window=self.ready_window()
        session=window.session
        session.busy=True
        session.run_id=srfixtures.ID
        session.cli='fixture'
        with patch('ui.session.read_snapshot',side_effect=lambda *_:(time.sleep(.06) or srfixtures.snapshot(True,'exited'))), patch(
                'ui.session.read_history',return_value=[]), patch('ui.session.sr.request_control') as stop:
            session.poll()
            self.assertTrue(session.stop())
            self.drain(.2)
            stop.assert_not_called()
        window.update_controls()
        self.assertFalse(session.busy)
        self.assertTrue(window.m9a_start.isEnabled())
        self.assertTrue(window.pages['starrail'].findChild(QPushButton, 'M9AHistory').isEnabled())

    def test_cross_game_protection_prevents_submission(self):
        from PySide6.QtWidgets import QMessageBox
        window=self.ready_window()
        def approve(*args):
            self.session.execution_protected=True
            return QMessageBox.StandardButton.Yes
        self.session.execution_protected=True
        with patch.object(window.session,'start') as sr_start:
            window.start_task()
            sr_start.assert_not_called()
        self.session.execution_protected=False
        with patch('ui.window.QMessageBox.question',side_effect=approve), patch.object(window.m9a_session,'start') as m_start:
            window.start_m9a()
            m_start.assert_not_called()

class UnifiedOperationsTests(unittest.TestCase):
    setUp = PollingControlsTests.setUp
    window = PollingControlsTests.window
    wait = PollingControlsTests.wait
    drain = PollingControlsTests.drain
    ready_window = PollingControlsTests.ready_window
    def test_unrelated_rail_config_review_allows_single_start_and_has_named_queue_feedback(self):
        w = self.ready_window()
        w.session.remote_busy = True
        w.settings_errors['starrail'] = '模拟崩铁路径异常'
        w.sequence.block_reason = '崩铁 · 上游配置缺失，待复核'
        w.sequence.message = '队列中断：' + w.sequence.block_reason + '：fixture/config.yaml'
        w.update_controls()
        self.assertEqual(w.library_message.text(), w.sequence.block_reason)
        self.assertIn('config.yaml', w.library_message.toolTip())
        self.assertTrue(w.m9a_start.isEnabled())
        with patch.object(w.m9a_session, 'query', return_value=True) as query:
            w.session.observed_execution = True
            w.update_controls()
            self.assertFalse(w.m9a_start.isEnabled())
            w.begin_single('1999')
            query.assert_not_called()
            w.session.observed_execution = False
            w.begin_single('1999')
            query.assert_called_once()

    def test_browsing_never_changes_stop_target_and_stop_is_sent_once(self):
        from test_gui import ID
        w = self.ready_window()
        s = w.session
        s.busy, s.run_id, s.cli = True, ID, 'fixture'
        w.single_active = 'starrail'
        def stop():
            s.stop_requested = True
            return True
        with patch.object(s, 'stop', side_effect=stop) as send:
            w.show_detail('1999')
            w.stop_task()
            w.show_overview()
            w.stop_task()
            self.drain(.03)
            send.assert_called_once()
            self.assertIsNone(w.current_game)
            self.assertEqual(w.active_game(), 'starrail')
        s.busy = False
        w.update_controls()
        self.assertFalse(w.stop_button.isEnabled())
        self.assertIsNone(w.single_active)

    def test_pending_start_stop_waits_for_id_and_vetoes_close(self):
        from test_gui import ID
        w = self.ready_window()
        s = w.session
        w.single_active = 'starrail'
        s.busy, s.pending, s.pending_kind = True, True, 'start'
        s.run_id = None
        with patch.object(s, 'stop', return_value=True) as send:
            w.stop_task()
            self.assertTrue(s.stop_requested)
            send.assert_not_called()
            s.pending, s.pending_kind, s.run_id = False, None, ID
            w.update_controls()
            self.drain(.03)
            send.assert_called_once()

    def test_stop_during_preflight_cancels_dispatch(self):
        from test_gui import status
        w = self.ready_window()
        with patch('ui.session.sr.query_status', side_effect=lambda _: (time.sleep(.03) or status())), patch.object(w.session, 'start') as start:
            w.start_task()
            self.assertIsNotNone(w.launch_intent)
            w.show_detail('zzz')
            w.stop_task()
            self.drain(.12)
            start.assert_not_called()
            self.assertIsNone(w.launch_intent)

    def test_manual_stop_guides_user_without_releasing_protection(self):
        w = self.ready_window()
        for game, guidance in [('1999', '请在 M9A 中停止'), ('zzz', 'F10')]:
            with self.subTest(game=game), patch('ui.session.sr.request_control') as control:
                session = w.sequence.sessions[game]
                if game == '1999':
                    session.launch = Mock()
                else:
                    session.cli.process = Mock()
                w.single_active, session.busy = game, True
                w.show_overview()
                w.stop_task()
                self.assertIn(guidance, w.state_label.text())
                self.assertTrue(session.busy)
                control.assert_not_called()
                if game == '1999':
                    session.launch = None
                else:
                    session.cli.process = None
                session.busy = False
                w.update_controls()

    def test_global_queue_stop_ignores_browsed_page(self):
        w = self.ready_window()
        w.sequence.active, w.sequence.current = True, 'zzz'
        w.show_detail('1999')
        w.navigate('settings')
        self.assertTrue(w.stop_button.isEnabled())
        with patch.object(w.sequence, 'persist'), patch.object(w.session, 'stop') as stop:
            w.stop_task()
            self.assertTrue(w.sequence.stopping)
            stop.assert_not_called()
        w.sequence.active = False

    def test_saved_path_and_default_cleanup_used_by_single_and_queue(self):
        from test_gui import status
        from config import load_settings, save_settings
        from ui.window import MainWindow
        w = self.ready_window()
        save_settings('saved-m7a.exe', path=w.settings_path, close_game=False)
        with patch('ui.session.Session.history'):
            w = MainWindow(settings_path=w.settings_path)
            APP.processEvents()
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.session.shutdown)
        self.addCleanup(w.m9a_session.shutdown)
        self.addCleanup(w.zzz_session.shutdown)
        self.addCleanup(w.sequence.shutdown)
        with patch('ui.session.sr.query_status', return_value=status()), patch('ui.session.has_active_worker', return_value=False), patch.object(w.session, 'start', return_value=True) as start:
            w.start_task()
            deadline = time.monotonic() + 2
            while w.launch_intent is not None and time.monotonic() < deadline:
                self.drain(.01)
            start.assert_called_once_with('saved-m7a.exe', 'routine', close_game=True)
        w.single_active = None
        w.sequence.start(['starrail'])
        w.sequence.timer.stop()
        self.assertEqual(w.sequence.settings['starrail'], load_settings(w.settings_path))
        self.assertEqual(w.sequence.settings['starrail']['cli'], 'saved-m7a.exe')
        self.assertTrue(w.sequence.settings['starrail']['close_game'])
        w.sequence.active = False
        w.sequence.shutdown()

    def test_m9a_preflight_is_automatic_no_confirmation_and_preserves_blocker(self):
        w = self.ready_window()
        profile = SimpleNamespace(version='fixture', start_blocker='', tasks=['task'], connection_note='', instance='default')
        with patch.object(w.m9a_session, '_profile', return_value=profile) as check, patch.object(w.m9a_session, 'start', return_value=True) as start, patch('ui.window.QMessageBox.question') as confirm:
            w.start_m9a()
            self.drain(.08)
            check.assert_called_once_with(w.saved['1999']['executable'], w.saved['1999']['instance'])
            start.assert_called_once_with(close_mumu=True, quit_m9a=True)
            confirm.assert_not_called()
        # Actual adapter rejects a freshly checked invalid profile; no process creation.
        profile.start_blocker = '配置不安全'
        with patch.object(w.m9a_session, '_profile', return_value=profile), patch('games.m9a.start') as launch:
            w.start_m9a()
            self.drain(.08)
            launch.assert_not_called()
            self.assertIn('配置不安全', w.m9a_session.message)

    def test_dispatcher_error_retains_only_its_live_step(self):
        w = self.ready_window()
        q, s = w.sequence, w.session
        q.active, q.current, q.stage = True, 'starrail', 'running'
        s.busy = True
        w.update_sequence()
        with patch.object(q, 'persist'):
            q.finish('模拟调度器异常')
        self.assertEqual(w.active_game(), 'starrail')
        s.busy = False
        w.update_controls()
        self.assertIsNone(w.active_game())
        # A later protected record is not an owned live step of the finished queue.
        s.busy = True
        w.update_controls()
        self.assertIsNone(w.active_game())
        self.assertFalse(w.stop_button.isEnabled())
