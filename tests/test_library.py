"""Overview and launch-only games: temporary settings, no real processes."""
import os
import json
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, PropertyMock, patch
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton, QWidget
from games import launch_only, pc_game, upstream_gui
from ui.window import MainWindow
from ui.theme import apply_theme

APP = QApplication.instance() or QApplication([])


class LibraryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name in launch_only.EXES.values():
            (self.root/name).touch()

    def test_settings_navigation_and_atomic_save(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
            try:
                w.show()
                APP.processEvents()
                nav = w.navigation
                self.assertTrue(nav.isHidden())
                nav.edge.click()
                self.assertTrue(nav.isVisible())
                deadline = time.monotonic() + 1
                while nav.progress == 0 and time.monotonic() < deadline:
                    QTest.qWait(5)
                self.assertGreater(nav.progress, 0)
                self.assertLess(nav.progress, 1)
                QTest.keyClick(w, Qt.Key.Key_Escape)
                closing_position = nav.pos()
                nav.open()
                self.assertEqual(nav.pos(), closing_position)
                QTest.qWait(nav.OPEN_MS + 60)
                nav.links['zzz'].click()
                self.assertEqual(w.current_game, 'zzz')
                self.assertIsNone(w.pages['zzz'].findChild(QPushButton, 'M9ANav'))
                QTest.qWait(nav.CLOSE_MS + 60)
                self.assertTrue(nav.isHidden())
                nav.open()
                nav.links[None].click()
                self.assertIsNone(w.current_game)
                QTest.qWait(nav.CLOSE_MS + 60)
                nav.open()
                nav.links['settings'].click()
                page = w.settings_page
                self.assertTrue(page.isVisible())
                QTest.qWait(nav.CLOSE_MS + 60)
                self.assertTrue(nav.isHidden())
                self.assertFalse(page.save.isEnabled())
                page.inputs['ark_game'].setText(str(self.root))
                page.inputs['arknights'].setText(str(self.root))
                page.commit()
                self.assertIn('不同配置文件', page.note.text())
                self.assertFalse((self.root/'launch_only.json').exists())
                page.reset()
                self.assertFalse(page.undo.isEnabled())
                page.inputs['ark_game'].setText(str(self.root))
                w.sequence.active = True
                page.commit()
                self.assertIn('等待', page.note.text())
                w.sequence.active = False
                with patch.object(w, 'detail_message', return_value=True), patch.object(w, 'close') as close:
                    page.commit()
                    close.assert_called_once()
                self.assertEqual(launch_only.load(self.root/'launch_only.json')['arknights'],
                                 str(self.root/'Arknights.exe'))
            finally:
                w.sequence.active = False
                w.close()
                w.deleteLater()

    def test_endfield_bindings_survive_invalid_arknights_fields(self):
        for filename, value in [('launch_only.json', 'game'), ('launch_only_upstream.json', 'upstream')]:
            (self.root / filename).write_text(json.dumps(dict(arknights=17, endfield=value)), encoding='utf-8')
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json', inspect=True)
            try:
                self.assertEqual(w.saved['endfield'], dict(executable='upstream', launcher='game'))
                self.assertEqual(w.launch_settings['arknights'], '')
            finally:
                w.close()

    def test_paths_are_independent_and_reject_launcher_or_missing_exe(self):
        path = self.root/'launch_only.json'
        for game, name in launch_only.EXES.items():
            launch_only.save(path, game, str(self.root/name))
        self.assertEqual(launch_only.load(path), {g: str(self.root/n) for g,n in launch_only.EXES.items()})
        original = path.read_bytes()
        for value in ('', str(self.root/'launcher.exe'), str(self.root/'missing/Arknights.exe')):
            with self.assertRaises(ValueError):
                launch_only.save(path, 'arknights', value)
        with self.assertRaisesRegex(ValueError, '鹰角启动器'):
            launch_only.save(path, 'endfield', str(self.root/'Endfield.exe'))
        self.assertEqual(path.read_bytes(), original)

    def test_arknights_cold_launch_and_reuse_do_not_write_daily_records(self):
        before = list(self.root.iterdir())
        path = self.root/'Arknights.exe'
        row = dict(name=path.name, path=str(path), pid=42, created=123, window=456)
        with patch.object(upstream_gui, '_processes', side_effect=[[], [], [row]]), patch.object(
                pc_game.subprocess, 'Popen', return_value=Mock(pid=42, poll=Mock(return_value=None))) as launch:
            result, _ = launch_only.prepare(str(path), 'arknights', protected=lambda: False, progress=Mock())
            self.assertEqual(result.pid, 42)
            launch.assert_called_once_with([str(path)], cwd=path.parent)
        with patch.object(upstream_gui, '_processes', return_value=[row]), patch.object(pc_game.subprocess, 'Popen') as launch:
            self.assertEqual(launch_only.prepare(str(path), 'arknights', protected=lambda: True, progress=Mock())[0].pid, 42)
            launch.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), before)

    def test_endfield_reuses_verified_window_and_respects_protection(self):
        path = self.root/'Launcher.exe'
        client = self.root/'games/Endfield Game/Endfield.exe'
        upstream = self.endfield_config(path, client)
        before = list(self.root.iterdir())
        row = dict(name=client.name, path=str(client), pid=42, created=123, window=456)
        with patch.object(upstream_gui, '_processes', return_value=[row]) as scan, patch.object(os, 'startfile') as launch, patch(
                'subprocess.run', side_effect=AssertionError('复用窗口时不调用 MaaEnd')), patch(
                'subprocess.Popen', side_effect=AssertionError('禁止直启客户端')):
            result, _ = launch_only.prepare(str(path), 'endfield', str(upstream), protected=lambda: True, progress=Mock())
            self.assertEqual(result.pid, 42)
            scan.assert_called_once_with(names=('Endfield.exe',))
            launch.assert_not_called()

            scan.return_value = []
            with self.assertRaisesRegex(RuntimeError, '会话保护'):
                launch_only.prepare(str(path), 'endfield', str(upstream), protected=lambda: True, progress=Mock())
            launch.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), before)

    def endfield_config(self, launcher, client):
        exe = self.root/'MaaEnd.exe'
        exe.touch()
        client.parent.mkdir(parents=True)
        client.touch()
        (self.root/'interface.json').write_text('{"name":"MaaEnd","interface_version":2}')
        options = dict(LaunchGamePCRegion=dict(type='select', caseName='CN'),
                       LaunchGamePCLauncherPath=dict(type='select', caseName='Manual'),
                       LaunchGamePCLauncherExe=dict(type='input', values=dict(LauncherExe=str(launcher))))
        instance = dict(id='demo', name='demo', controllerName='Win32-Front',
                        tasks=[dict(taskName='__MXU_PRETASK__LaunchGamePC', enabled=True, optionValues=options)])
        folder = self.root/'config'
        folder.mkdir()
        (folder/'mxu-MaaEnd.json').write_text(json.dumps(dict(instances=[instance])))
        return exe

    def test_endfield_pretask_checks_result_and_window(self):
        import json
        launcher = self.root / 'Launcher.exe'
        upstream = self.root / 'MaaEnd.exe'
        upstream.touch()
        helper = self.root / 'agent/go-service.exe'
        helper.parent.mkdir()
        helper.touch()
        client = self.root / 'games/Endfield Game/Endfield.exe'
        self.endfield_config(launcher, client)
        row = dict(name=client.name, path=str(client), pid=42, created=123, window=456)
        progress = Mock()
        def prepare():
            return launch_only.prepare('', 'endfield', str(upstream),
                                       protected=lambda: False, progress=progress)
        with patch('games.maaend.check_idle'), patch.object(upstream_gui, '_processes') as scan, patch(
                'subprocess.run') as run:
            run.return_value.returncode = 0
            scan.side_effect = [[], [], [row]]
            self.assertEqual(prepare()[0].pid, 42)
            args = run.call_args.args[0]
            self.assertEqual(args[:3], [str(helper), '--pretask', 'LaunchGamePC'])
            self.assertEqual(json.loads(args[3]), {
                'LaunchGamePCRegion': 'CN', 'LaunchGamePCLauncherPath': 'Manual',
                'LaunchGamePCLauncherExe': {'LauncherExe': str(launcher)}, 'LaunchGamePCGameSetting': 'Yes',
                'LaunchGamePCDisplayType': 'Fullscreen', 'LaunchGamePCResolution': '2560x1600'})
            self.assertEqual(run.call_args.kwargs['cwd'], self.root)
            progress.assert_any_call('正在通过 MaaEnd 打开终末地，等待启动或游戏更新…')
            for rows, error in [([], '未找到可信'), ([dict(row, path=str(launcher))], '映像路径')]:
                scan.side_effect = [[], [], rows]
                with self.assertRaisesRegex(RuntimeError, error):
                    prepare()
            scan.side_effect = [[], []]
            run.return_value.returncode = 1
            run.return_value.stdout = 'launcher unavailable'
            with self.assertRaisesRegex(RuntimeError, 'launcher unavailable'):
                prepare()

    def test_protection_unknown_identity_and_failure_do_not_report_opened(self):
        path = self.root/'Arknights.exe'
        for rows in ([], [dict(name=path.name, path=None, pid=42, created=123, window=456)]):
            with patch.object(upstream_gui, '_processes', return_value=rows), patch.object(pc_game.subprocess, 'Popen') as launch:
                with self.assertRaises(RuntimeError):
                    launch_only.prepare(str(path), 'arknights', protected=lambda: True, progress=Mock())
                launch.assert_not_called()
        with patch.object(upstream_gui, '_processes', return_value=[]), patch.object(pc_game.subprocess, 'Popen', side_effect=PermissionError('denied')):
            with self.assertRaisesRegex(RuntimeError, '官方工具'):
                launch_only.prepare(str(path), 'arknights', protected=lambda: False, progress=Mock())

    def test_open_timing_records_cold_reuse_and_failed_requests(self):
        client = self.root / 'Arknights.exe'
        client.touch()
        launch_only.save(self.root / 'launch_only.json', 'arknights', str(client))
        with patch.object(MainWindow, 'refresh_today'), patch.object(MainWindow, 'refresh_m9a_today'):
            window = MainWindow(settings_path=self.root / 'settings.json')
            with patch.object(window.session, 'history'):
                APP.processEvents()
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.upstream_pool.shutdown)
        game_row = dict(name=client.name, path=str(client), pid=42, created=123, window=456)
        upstream = upstream_gui.Inspection(self.root / 'MAA.exe')

        def wait_for_result():
            deadline = time.monotonic() + 2
            while (window.game_open_pending or window.upstream_pending) and time.monotonic() < deadline:
                APP.processEvents()
                time.sleep(.005)
            self.assertFalse(window.game_open_pending or window.upstream_pending)

        reply = Mock(returncode=0)
        reply.stdout = b'[]'
        with patch.object(upstream_gui.subprocess, 'run', return_value=reply) as query, patch.object(
                pc_game.subprocess, 'Popen', return_value=Mock(pid=42, poll=Mock(return_value=None))) as launch, patch.object(
                upstream_gui, 'activate') as activate, patch.object(upstream_gui, 'inspect', return_value=upstream), patch.object(
                upstream_gui, 'launch') as open_upstream, patch.object(window, 'detail_message'):
            query.side_effect = [reply, reply, Mock(returncode=0, stdout=json.dumps([game_row]).encode())]
            window.open_game('arknights')
            wait_for_result()
            launch.assert_called_once()

            query.side_effect = None
            reply.stdout = json.dumps([game_row]).encode()
            window.open_game('arknights')
            wait_for_result()
            launch.assert_called_once()

            activate.side_effect = RuntimeError('foreground denied')
            window.open_game('arknights')
            wait_for_result()
            launch.assert_called_once()

            window.open_upstream('arknights')
            wait_for_result()
            open_upstream.assert_called_once_with('arknights', upstream.executable)

        records = [json.loads(line) for line in window.open_timing_path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(len({record['request_id'] for record in records}), 4)
        cold, reuse, failure, submitted = records
        self.assertEqual([r['mode'] for r in records], ['cold_start', 'window_reuse', 'window_reuse', 'cold_start'])
        self.assertEqual([r['result'] for r in records],
                         ['foreground_succeeded', 'foreground_succeeded', 'foreground_failed', 'submitted'])
        self.assertEqual([r['process_queries']['count'] for r in records], [3, 1, 1, 0])
        self.assertGreaterEqual(cold['process_queries']['elapsed_ms'], 0)
        stages = cold['stages']
        order = ('clicked', 'worker_started', 'preflight_completed', 'launch_requested',
                 'launch_returned', 'window_verified', 'foreground_started', 'foreground_finished', 'finished')
        elapsed = [stages[name]['elapsed_ms'] for name in order]
        self.assertEqual(elapsed, sorted(elapsed))
        self.assertNotIn('launch_requested', reuse['stages'])
        self.assertNotIn('window_verified', submitted['stages'])
        self.assertNotIn('foreground_started', submitted['stages'])
        self.assertEqual(failure['error_type'], 'RuntimeError')

    def test_starrail_unreadable_record_keeps_protection_and_offers_readonly_review(self):
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.sequence.shutdown)
        s, q = w.session, w.sequence
        self.addCleanup(s.shutdown)
        s.busy, s.phase, s.run_id = True, 'unknown', '20300103-100000-0004'
        error = r"记录不可读：[Errno 2] D:\demo\logs\runs\record.json"
        s.last_result = dict(run_id=s.run_id, daily_state='unknown', state='unknown',
                             record_unreadable=True, daily_reason=error, error=error)
        q.active, q.stage, q.current, q.key = True, 'running', 'starrail', s.run_id
        try:
            w.update_controls()
            w.refresh_today()
            self.assertEqual(w.library_state.text(), '崩铁 · 待复核')
            self.assertEqual(w.library_message.text(), '崩铁 · 运行记录不可读')
            self.assertEqual(w.today_results['starrail'][0].text(), '运行记录不可读')
            self.assertIn('[Errno 2]', w.library_message.toolTip())
            self.assertFalse(w.starrail_review.isHidden())
            self.assertTrue(w.pages['starrail'].isAncestorOf(w.starrail_review))
            self.assertFalse(w.starrail_review.isEnabled())
            self.assertIn('顺序日常', w.starrail_review_note.text())
            q.active = False
            w.single_active = 'starrail'
            s.cli = 'fixture'
            s.pending, s.pending_kind = True, 'poll'
            w.update_controls()
            self.assertFalse(w.starrail_review.isEnabled())
            self.assertIn('正在读取', w.starrail_review_note.text())
            s.pending, s.pending_kind = False, None
            w.update_controls()

            def drain():
                until = time.monotonic() + 2
                while s.pending and time.monotonic() < until:
                    APP.processEvents()
                    time.sleep(.005)
                self.assertFalse(s.pending)

            with patch.object(s.pool, 'submit', side_effect=RuntimeError('closed')):
                w.starrail_review.click()
                self.assertIn('读取请求未提交', w.starrail_review_note.text())
                self.assertTrue(w.starrail_review.isEnabled())
                self.assertFalse(s.pending)

            unreadable = dict(s.last_result, terminal=False, worker='unknown', log='')
            with patch('ui.session.read_snapshot', return_value=unreadable) as read, patch.object(s, 'start') as start:
                w.starrail_review.click()
                self.assertIn('正在读取', w.starrail_review_note.text())
                self.assertFalse(w.starrail_review.isEnabled())
                w.starrail_review.click()
                drain()
                read.assert_called_once_with('fixture', s.run_id, archive=False)
                start.assert_not_called()
            self.assertIn('仍无法读取记录', w.starrail_review_note.text())
            self.assertNotIn('Errno', w.starrail_review_note.text())
            self.assertTrue(w.starrail_review.isEnabled())

            terminal = dict(unreadable, task='routine', daily_state='upstream_success', state='upstream_success',
                            worker='exited', terminal=True, record_unreadable=False, error='', daily_reason='')
            s.game_close = dict(enabled=True)
            with patch('ui.session.read_snapshot', return_value=terminal) as read, patch.object(s, 'query') as query, patch(
                    'ui.session.starrail_close.follow') as follow, patch('ui.session.save_game_close') as save:
                w.starrail_review.click()
                drain()
                read.assert_called_once_with('fixture', s.run_id, archive=False)
                query.assert_not_called()
                follow.assert_not_called()
                save.assert_not_called()
                self.assertTrue(s.busy)
                self.assertEqual(s.phase, 'unknown')
                self.assertIn('已重新读取', w.starrail_review_note.text())
                follow.return_value = dict(reason='模拟收尾')
                s.poll()
                drain()
                follow.assert_called_once()
                query.assert_called_once_with('fixture', after_run=True)
            self.assertEqual(s.phase, 'finished')
            self.assertTrue(s.remote_busy)
            self.assertTrue(w.starrail_review.isHidden())
            from datetime import datetime
            from games.starrail_summary import game_day
            now = datetime.now().astimezone()
            scope = dict(account='fixture', refresh_hour=4, day=game_day(now, 4))
            old = dict(terminal, started_at=now.isoformat(), lock_acquired=True, summary_scope=scope,
                       daily_state='unknown', state='unknown')
            w.records = [old]
            w.viewing = None
            with patch('ui.window.read_summary_scope', return_value=scope), patch.object(s, 'history') as history, patch(
                    'ui.history_review.read_snapshot', return_value=dict(old, daily_state='failed', state='failed')) as read, patch(
                    'ui.session.starrail_close.follow') as close:
                w.refresh_today()
                w.show_history('starrail')
                history.assert_called_once_with(w.saved['starrail']['cli'], archive=False)
                action = self.history_action(w.history_dialog)
                with patch('ui.history_review.stamp', return_value=((self.root/'run.json', 1, 1),)):
                    w.refresh_today()
                    self.check_once(w, w.pages['starrail'].findChild(QPushButton, 'DetailReview'))
                    self.assertTrue(action.isHidden())
                read.assert_called_once_with(w.saved['starrail']['cli'], old['run_id'], archive=False)
                close.assert_not_called()
                self.assertEqual(w.overview_results['starrail'][1].text(), '执行失败')
                self.assertEqual(old['state'], 'unknown')
                w.history_dialog.close()
            self.assertFalse(q.active)
        finally:
            q.active, s.busy = False, False

    def test_ended_unknown_m9a_interrupts_queue_and_offers_release_without_restart(self):
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
            self.addCleanup(w.deleteLater)
            for session in w.sequence.sessions.values():
                self.addCleanup(session.shutdown)
            q, m = w.sequence, w.m9a_session
            self.addCleanup(q.shutdown)
            key = 'b' * 32
            record = dict(request_id=key, executable='fixture.exe', instance='default', tasks=['fixture'],
                          process='入口进程已退出', created_at='2026-12-10T13:03:01+08:00',
                          state='unknown', upstream_outcome='unknown', entry_verified=True, exit_code=0,
                          session_status='ended', execution_end=dict(ended=True, target_released=True,
                              source='owned_process_exit+inventory'))
            m.store.mkdir(exist_ok=True, parents=True)
            marker = m.store/'active.json'
            for path in (marker, m.store/(key+'.json')):
                path.write_text(json.dumps(record), encoding='utf-8')
            # 隔离本机三月七历史，避免其他游戏的重复确认阻塞离屏测试。
            with patch('ui.repeat.data.history_files', return_value={}):
                self.assertTrue(q.start(['starrail', '1999', 'zzz']))
            q.timer.stop()
            m.busy, m.record, m.launch = True, record, Mock()
            q.active, q.stage, q.key, q.current = True, 'running', key, '1999'
            q.done = ['starrail']
            w.update_sequence()
            self.assertFalse(w.m9a_query.isEnabled())
            q.tick()
            self.assertFalse(q.active)
            self.assertEqual((q.key, q.done, q.results['zzz']), (key, ['starrail'], '尚未执行'))
            self.assertIn('解除本地保护', q.results['1999'])
            self.assertTrue(m.busy and marker.exists())
            self.assertTrue(w.m9a_query.isEnabled())
            def conflict_during_confirmation(*args, **kwargs):
                w.session.observed_execution = True
                return True
            with patch.object(w, 'detail_message', side_effect=conflict_during_confirmation):
                w.m9a_query.click()
            self.assertTrue(m.busy and marker.exists())
            w.session.observed_execution = False
            w.update_controls()
            with patch.object(w, 'detail_message', return_value=True), patch('games.m9a.related_processes', return_value=[]):
                w.m9a_query.click()
                deadline = time.monotonic() + 3
                while m.pending and time.monotonic() < deadline:
                    APP.processEvents()
                    time.sleep(.01)
            self.assertFalse(m.busy or marker.exists() or q.active)
            self.assertEqual(m.record['upstream_outcome'], 'unknown')
            self.assertFalse(w._upstream_protected('1999', Path(record['executable'])))

    def test_today_review_actions_keep_occupancy_and_saved_result_separate(self):
        from datetime import datetime
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
        self.addCleanup(w.deleteLater)
        for session in w.sequence.sessions.values():
            self.addCleanup(session.shutdown)
        self.addCleanup(w.sequence.shutdown)
        z = w.zzz_session
        key = 'a' * 32
        from games import zzz_cli
        w.saved['zzz']['root'] = str(self.root)
        record = dict(request_id=key, state='unknown', error='范围待复核', session_ended=True,
                      command=[str(self.root / zzz_cli.EXE), *zzz_cli.ARGS],
                      requested_at=datetime.now().astimezone().isoformat())
        z.cli.record = record
        with patch.object(type(z.cli), 'protected', new_callable=PropertyMock, return_value=False):
            w.update_controls()
            w.show_zzz()
            dialog, (_, diagnostics_note) = w.diagnostics['zzz']
            w.show_diagnostics('zzz')
            self.addCleanup(dialog.close)
            self.assertIs(w.zzz_query.window(), dialog)
            with patch('ui.zzz_session.zzz.inspect_occupancy', return_value=dict(
                    request_guard=False, occupied=False, message='未发现已知一条龙执行占用')) as work:
                w.zzz_query.click()
                self.assertIn('正在', diagnostics_note.text())
                w.zzz_query.click()
                self.drain_review(lambda: z.pending)
                work.assert_called_once()
                self.assertIn('占用检查完成', diagnostics_note.text())
                self.assertEqual(w.today_results['zzz'][0].text(), '无法重新判定')
            from games.zzz_support import AdapterError
            from PySide6.QtWidgets import QDialog, QComboBox
            self.assertEqual(w.today_results['zzz'][0].text(), '无法重新判定')
            self.assertIn('缺少当次启用应用范围证据', w.today_results['zzz'][1].toolTip())
            external = w.pages['zzz'].findChild(QPushButton, 'DetailReview')
            self.assertTrue(external.isHidden())
            missing = dict(record, request_id='d'*32)
            folder = z.cli.store / 'requests'
            folder.mkdir(parents=True, exist_ok=True)
            for ext in ('.json', '.log'):
                (folder / (key + ext)).write_text('fixture', encoding='utf8')
            record.update(result_scope=dict(enabled=['email'], fingerprint='a'*64, log_sha256='b'*64))
            w.show_zzz()
            other = dict(record, request_id='b'*32)
            success = dict(record, request_id='c'*32, state='success')
            with patch('games.zzz_cli.history', return_value=[record, other, success, missing]), patch(
                    'games.zzz_support.history', return_value=[]), patch.object(z.cli, 'replay_for_display', return_value=None):
                w.show_zzz_history()
            history = w.findChild(QDialog, 'GameHistory')
            self.addCleanup(history.close)
            action = self.history_action(history)
            picker = history.findChild(QComboBox)
            self.assertIs(action.window(), history)
            with patch.object(z.cli, 'review_archived_result', side_effect=AdapterError('归档推进不完整')) as read:
                self.check_once(w, external)
                self.assertTrue(action.isHidden())
                read.assert_called_once_with(key)
            self.assertEqual(w.today_results['zzz'][0].text(), '已检查，结果仍未知')
            self.assertIn('归档推进不完整', w.today_results['zzz'][1].toolTip())
            self.assertEqual(w.overview_results['zzz'][1].text(), '已检查，结果仍未知')
            picker.setCurrentIndex(2)
            self.assertTrue(action.isHidden())
            picker.setCurrentIndex(3)
            self.assertTrue(action.isHidden())
            self.assertIn('无法重新判定', picker.currentText())
            picker.setCurrentIndex(1)
            with patch.object(z.cli, 'review_archived_result', return_value=(other['request_id'], 'success', '')) as read:
                self.check_once(w, action)
                read.assert_called_once_with(other['request_id'])
            self.assertEqual(w.today_results['zzz'][0].text(), '已检查，结果仍未知')
            picker.setCurrentIndex(0)
            self.assertTrue(action.isHidden())
            with patch('ui.history_review.stamp', return_value=((folder/'x.json', 1, 1), (folder/'x.log', 1, 1))):
                picker.setCurrentIndex(1)
                picker.setCurrentIndex(0)
                self.assertFalse(action.isHidden())
                with patch.object(z.cli, 'review_archived_result', return_value=(key, 'success', '')):
                    self.check_once(w, action)
                self.assertEqual(w.today_results['zzz'][0].text(), '已完成')
            self.assertEqual(record['state'], 'unknown')
            self.assertFalse(w.sequence.active)
            self.assertNotIn('arknights', w.today_results)

    def history_action(self, dialog):
        return next(b for b in dialog.findChildren(QPushButton) if b.text() == '复核本次记录')

    def drain_review(self, pending):
        until = time.monotonic() + 2
        while pending() and time.monotonic() < until:
            APP.processEvents()
            time.sleep(.005)
        self.assertFalse(pending())

    def check_once(self, w, action):
        self.assertFalse(action.isHidden())
        action.click()
        self.assertTrue(w.review_pending)
        self.assertFalse(action.isEnabled())
        action.click()
        self.drain_review(lambda: w.review_pending)
        self.assertTrue(action.isHidden())

    def test_detail_replays_original_m9a_log_without_opening_history(self):
        from datetime import datetime
        from PySide6.QtWidgets import QLabel
        from tests.test_m9a_result import DailyResultTests
        from games import m9a_result

        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today') as refresh:
            w = MainWindow(settings_path=self.root/'settings.json')
            self.addCleanup(w.deleteLater)
            for session in w.sequence.sessions.values():
                self.addCleanup(session.shutdown)
            self.addCleanup(w.sequence.shutdown)
            fixture = DailyResultTests()
            fixture.store = Path(w.m9a_session.store)
            fixture.store.mkdir(parents=True, exist_ok=True)
            fixture.exe = self.root / 'm9a.exe'
            path = fixture.add_run(8, ['Awards'], failure='Awards', terminal='NOT_STARTED')
            files = {p: p.read_bytes() for p in (path, path.with_suffix('.log'))}
            now = datetime.fromisoformat('2026-11-14T09:00:00+08:00')

            def render():
                data = m9a_result.read_today(fixture.exe, 'default', fixture.store, now=now)
                w.show_m9a_today(w.m9a_today_request, data)

            with patch('ui.window.datetime', wraps=datetime) as clock:
                clock.now.return_value = now
                refresh.side_effect = render
                render()
                page = w.pages['1999']
                action = page.findChild(QPushButton, 'DetailReview')
                self.check_once(w, action)
                self.assertTrue(any(path.stem[:8] in l.text() and '确认领取奖励失败' in l.text()
                                    and '仍未知' in l.text() for l in page.findChildren(QLabel)))
                self.assertEqual(w.overview_results['1999'][1].text(), '领取奖励失败')
                self.assertEqual(w.today_results['1999'][0].text(), '领取奖励失败')
                self.assertTrue(any('未发现新的有效证据' in l.text() for l in page.findChildren(QLabel)))
                self.assertFalse(w.sequence.active)
                self.assertIsNone(w.pages['endfield'].findChild(QPushButton, 'DetailReview'))
                self.assertEqual(files, {p: p.read_bytes() for p in files})
                fixture.add_run(9, ['Awards'])
                render()
                self.assertTrue(action.isHidden())
                self.assertEqual(w.today_results['1999'][0].text(), '已完成')

    def test_today_m9a_reread_and_endfield_confirmation(self):
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
        self.addCleanup(w.deleteLater)
        for session in w.sequence.sessions.values():
            self.addCleanup(session.shutdown)
        self.addCleanup(w.sequence.shutdown)
        from PySide6.QtWidgets import QDialog, QLabel
        record = dict(request_id='a'*32, state='unknown', pid=12, exit_code=0,
                      upstream_outcome='unknown', session_evidence=dict(failed_tasks=['领取奖励']),
                      manually_released=True, execution_end=dict(target_released=True))
        with patch('games.m9a.read_history', return_value=[record]):
            w.show_m9a_history()
        history = w.findChild(QDialog, 'GameHistory')
        self.addCleanup(history.close)
        action = self.history_action(history)
        with patch('ui.history_review.read', return_value=('unknown','确认领取奖励失败，缺少可信的整体结束记录',record)), patch.object(
                w.m9a_session, 'read_today') as read:
            self.check_once(w, action)
            read.assert_called_once()
        self.assertTrue(any('确认领取奖励失败' in l.text() for l in history.findChildren(QLabel)))
        request = w.m9a_today_request
        result = dict(day=w.m9a_today_day, today=record, latest=None)
        w.show_m9a_today(request - 1, None)
        w.show_m9a_today(request, result)
        self.assertIn('已检查', w.today_results['1999'][1].toolTip())
        self.assertEqual(w.overview_results['1999'][1].text(), '领取奖励失败')
        self.assertEqual(w.today_results['1999'][0].text(), '领取奖励失败')
        self.assertIn('整体终态未确认', w.today_results['1999'][1].toolTip())
        self.assertIn('保护已解除', w.today_results['1999'][1].toolTip())
        self.assertEqual(record['upstream_outcome'], 'unknown')
        e = w.maaend_session
        e.cli.record = dict(request_id='old', state='unknown')
        with patch.object(type(e.cli), 'protected', new_callable=PropertyMock, return_value=True):
            w.update_controls()
            self.assertFalse(w.endfield_recover.isHidden())
            with patch.object(w, 'detail_message', side_effect=(False, True)), patch.object(e, 'recover', return_value=True) as recover:
                w.endfield_recover.click()
                recover.assert_not_called()
                w.endfield_recover.click()
                recover.assert_called_once_with(w.saved['endfield']['executable'])

    def test_open_upstream_offers_settings_for_missing_path(self):
        with patch('ui.session.Session.history'), patch('ui.window.MainWindow.refresh_m9a_today'):
            w = MainWindow(settings_path=self.root/'settings.json')
        self.addCleanup(w.deleteLater)
        self.addCleanup(w.upstream_pool.shutdown)
        self.addCleanup(w.sequence.shutdown)
        for session in w.sequence.sessions.values():
            self.addCleanup(session.shutdown)
        missing = str(self.root/'moved'/'MaaEnd.exe')
        settings_before = w.settings_page.inputs['endfield'].text()
        for path, expected in (('', '尚未配置'), (missing, missing)):
            with self.subTest(path=path), patch.object(w, 'detail_message', return_value=bool(path)) as dialog, patch.object(
                    upstream_gui, '_inspect_processes') as inspect, patch.object(upstream_gui, 'launch') as launch:
                w.launch_upstreams['endfield'] = path
                w.upstream_buttons['endfield'].click()
                self.drain_review(lambda: w.upstream_pending)
                inspect.assert_not_called()
                launch.assert_not_called()
                self.assertIn('终末地', dialog.call_args.args[2])
                self.assertIn(expected, dialog.call_args.args[2])
                self.assertEqual(dialog.call_args.kwargs['accept_text'], '前往设置')
                self.assertEqual(w.stack.currentWidget() is w.settings_page, bool(path))
                self.assertEqual(w.settings_page.inputs['endfield'].text(), settings_before)

    def test_overview_keeps_arknights_launch_only_and_has_endfield_details(self):
        settings_path = self.root / 'launch_only.json'
        for game, name in launch_only.EXES.items():
            launch_only.save(settings_path, game, str(self.root / name))
        saved = settings_path.read_bytes()
        with patch('subprocess.Popen', side_effect=AssertionError('no processes')), patch(
                'ui.session.read_history', return_value=[]), patch('ui.m9a_session.m9a_result.read_today', return_value=None):
            apply_theme(APP)
            w = MainWindow(settings_path=self.root/'settings.json')

            def check_status_tooltips(expected):
                self.assertEqual(w.library_state.text(), expected)
                self.assertEqual(w.library_state.toolTip(), '')
                for game, (_, _, status) in w.detail_status.items():
                    w.refresh_detail_status(game)
                    self.assertEqual(status.text(), expected)
                    self.assertEqual(status.toolTip(), '')
                self.assertIn(''.join(w.sequence.message.split()), ''.join(w.library_message.toolTip().split()))
                self.assertTrue(all(len(line) <= 50 for line in w.library_message.toolTip().splitlines()))

            try:
                w.show()
                APP.processEvents()
                self.assertEqual(w.overview_order(), ['starrail', '1999', 'zzz', *launch_only.GAMES])
                self.assertEqual(set(w.library_open_buttons), {'1999', 'starrail', 'zzz', *launch_only.GAMES})
                self.assertEqual(set(w.pages), {'1999', 'starrail', 'zzz', 'endfield'})
                self.assertEqual(w.stack.count(), 6)
                self.assertEqual(set(w.overview_checks), {'starrail','1999','zzz','endfield'})
                self.assertTrue(w.overview_checks['endfield'].isChecked())
                self.assertFalse(w.stop_button.isEnabled())
                q = w.sequence
                q.message = '等待执行（上次：队列中断，执行器错误）'
                w.update_sequence()
                check_status_tooltips('待命')
                w.show_open_game_status('arknights', '路径未配置')
                w.update_controls()
                self.assertIn('路径未配置', w.library_message.text())
                self.assertEqual(w.size(), w.minimumSize())
                header = w.library_page.findChild(QWidget, 'LibraryHeader').layout()
                self.assertEqual([header.itemAtPosition(0, col).widget().text() for col in range(2, 6)],
                                 ['游戏', '今日结果', '打开上游', '打开游戏'])
                for width in (980, 1220, 980):
                    w.resize(width, 600)
                    APP.processEvents()
                    for i, game in enumerate(w.overview_order()):
                        row = w.overview_list.itemWidget(w.overview_list.item(i))
                        upstream = row.findChild(QPushButton, 'OpenLibraryUpstream')
                        opening = row.findChild(QPushButton, 'OpenLibraryGame')
                        self.assertIs(upstream, w.upstream_buttons[game])
                        self.assertEqual(upstream.size(), opening.size())
                        for col, control in ((4, upstream), (5, opening)):
                            self.assertLessEqual(abs(control.geometry().center().x() - header.cellRect(0, col).center().x()), 1)
                        detail = row.findChild(QPushButton, 'GameName')
                        if game == 'arknights':
                            self.assertIsNone(detail)
                            self.assertFalse(row.findChild(QCheckBox).isEnabled())
                        else:
                            self.assertLessEqual(detail.geometry().right(), w.overview_list.viewport().width())
                buttons = (w.sequence_start, w.stop_button)
                geometry = [b.geometry() for b in buttons]
                q.active, q.stage, q.current = True, 'running', '1999'
                q.message = '正在执行 1999'
                w.update_sequence()
                APP.processEvents()
                check_status_tooltips('1999 · 等待日常开始')
                self.assertEqual(w.library_message.text(), '1999 · 等待日常开始')
                self.assertFalse(w.sequence_start.isEnabled())
                self.assertTrue(w.stop_button.isEnabled())
                q.key = 'current-request'
                with patch.dict(q.sessions, {'1999': Mock(busy=True, pending_kind=None, launch=True,
                        record={'request_id': q.key, 'session_status': 'entry_running',
                                'session_evidence': {'started': True}}, message='')}):
                    self.assertEqual(w.queue_caption(), '1999 · 正在执行日常')
                q.stopping = True
                w.m9a_session.launch = Mock()  # 当前任务仍在原进程内执行
                hint = '停止后续执行；请在 M9A 内停止当前任务'
                q.message = hint + '\n' + '很长的诊断信息' * 50
                w.update_sequence()
                APP.processEvents()
                self.assertEqual(w.library_message.text(), '1999 · 请在 M9A 中停止')
                check_status_tooltips('1999 · 停止中')
                self.assertEqual([b.geometry() for b in buttons], geometry)
                w.m9a_session.launch = None
                self.assertEqual(w.queue_caption(), '1999 · 等待执行器释放')
                q.stopping = False
                q.key = 'current-request'
                with patch.dict(q.sessions, {'1999': Mock(busy=True, operation_pending=False, message='待执行', record={
                        'request_id': q.key, 'upstream_outcome': 'failed'})}):
                    self.assertEqual(w.queue_caption(), '1999 · 等待执行器释放')
                    q.active, q.stage = False, 'ended'
                    q.message = '队列中断：1999 · 执行器错误'
                    self.assertEqual(w.queue_caption(), '1999 · 执行失败')
                    q.sessions['1999'].busy = False
                    w.refresh_library_status()
                    check_status_tooltips('队列已结束')
                    q.sessions['1999'].record['request_id'] = 'previous-request'
                    self.assertEqual(w.queue_caption(), '1999 · 队列中断，需核对')
                    q.message = '队列已停止；未执行的游戏不会启动'
                    self.assertEqual(w.queue_caption(), '队列已停止')
                    w.refresh_library_status()
                    check_status_tooltips('队列已结束')
                q.active, q.stopping, q.stage, q.current = False, False, 'idle', None
                w.update_sequence()
                with patch.object(w.zzz_session, 'message', '原 CLI 身份待核实，请先确认上游占用'):
                    w.zzz_session.busy = True
                    w.update_controls()
                    check_status_tooltips('绝区零 · 待复核')
                    self.assertEqual(w.library_message.text(), '绝区零 · 等待人工复核')
                    self.assertIn(w.zzz_session.message, w.library_message.toolTip())
                    w.m9a_session.busy = True
                    w.update_controls()
                    check_status_tooltips('待复核')
                    self.assertEqual(w.library_message.text(), '待复核')
                    self.assertIn(w.zzz_session.message, w.library_message.toolTip())
                    w.zzz_session.busy = w.m9a_session.busy = False
                    w.update_controls()
                with patch.object(w, 'open_game') as opening:
                    for game,b in w.library_open_buttons.items():
                        b.click()
                        opening.assert_called_with(game)
                w.show_detail('arknights')
                self.assertIs(w.stack.currentWidget(), w.library_page)
                for game, name in launch_only.EXES.items():
                    with patch.object(launch_only, 'prepare', side_effect=RuntimeError('模拟启动失败')) as prepare:
                        w.library_open_buttons[game].click()
                        deadline = time.monotonic() + 2
                        while w.game_open_pending and time.monotonic() < deadline:
                            APP.processEvents()
                            time.sleep(.005)
                        self.assertFalse(w.game_open_pending)
                        prepare.assert_called_once()
                        expected = (str(self.root / name), game)
                        if game == 'endfield':
                            expected += (w.launch_upstreams[game],)
                        self.assertEqual(prepare.call_args.args, expected)
                        self.assertIn('模拟启动失败', w.library_message.text())
                with patch.object(upstream_gui, '_processes', return_value=[]), patch.object(
                        os, 'startfile') as launcher, patch.object(upstream_gui, 'activate') as activate:
                    w.library_open_buttons['endfield'].click()
                    deadline = time.monotonic() + 2
                    while w.game_open_pending and time.monotonic() < deadline:
                        APP.processEvents()
                        time.sleep(.005)
                    self.assertFalse(w.game_open_pending)
                    self.assertIn('上游绝对路径', w.library_message.toolTip())
                    launcher.assert_not_called()
                    activate.assert_not_called()
                self.assertEqual(settings_path.read_bytes(), saved)
                w.show_detail('endfield')
                self.assertIs(w.stack.currentWidget(), w.pages['endfield'])
                self.assertEqual(w.today_results['endfield'][0].text(), '未执行')
                with patch.object(w.maaend_session.cli, 'record', dict(state='success',
                        game_close=dict(status='blocked', reason='PID=123，实际路径与预期不同'))):
                    w.refresh_detail_status('endfield')
                    self.assertEqual(w.daily_caption('endfield'), '日常已完成，未确认游戏退出')
                    self.assertIn('PID=123', w.detail_status['endfield'][1].toolTip())
                with patch.object(w.maaend_session, 'start', return_value=True) as start:
                    w.endfield_start.click()
                    start.assert_called_once_with(w.launch_upstreams['endfield'], w.launch_settings['endfield'])
                session = w.maaend_session
                with patch.object(session.cli, 'record', dict(state='unknown', session_ended=True,
                        exit_code=0, error='缺少任务结果：基质刷取')), patch.object(
                        type(session.cli), 'protected', new_callable=PropertyMock, return_value=True):
                    w.refresh_diagnostics('endfield')
                    note = w.diagnostics['endfield'][1][1].text()
                    self.assertIn('MaaEnd 已退出', note)
                    self.assertIn('检查占用并解除保护', note)
                    self.assertNotIn('F11', note)
                    self.assertIn('基质刷取', w.daily_caption('endfield'))
                session.cli.process = Mock()
                try:
                    w.single_active = 'endfield'
                    w.show_overview()
                    w.stop_button.click()
                    self.assertTrue(session.cli.stop_requested)
                    self.assertIn('请在 MaaEnd', w.library_message.text())
                finally:
                    session.cli.process = None
                    w.update_controls()
                w.show_detail('starrail')
                w.show_overview()
                self.assertIs(w.stop_button.parentWidget(), w.sequence_start.parentWidget())
                self.assertEqual(set(w.sequence.sessions), {'1999','starrail','zzz','endfield'})
            finally:
                w.sequence.shutdown()
                for s in w.sequence.sessions.values():
                    s.shutdown()
                w.upstream_pool.shutdown(wait=True)
                w.deleteLater()
