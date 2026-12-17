import ctypes
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from games import upstream_gui as upstream
from ui.window import MainWindow


APP = QApplication.instance() or QApplication([])


class UpstreamTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.inputs = {'1999': root / 'M9A' / 'm9a.exe',
                       'starrail': root / 'March 7th' / 'm7a.exe',
                       'zzz': root / 'One Dragon',
                       'arknights': root / 'MAAA' / 'MAA.exe',
                       'endfield': root / 'MaaEnd' / 'MaaEnd.exe'}
        self.targets = {'1999': self.inputs['1999'],
                        'starrail': self.inputs['starrail'].with_name(upstream.STAR_GUI),
                        'zzz': self.inputs['zzz'] / upstream.ZZZ_GUI,
                        'arknights': self.inputs['arknights'], 'endfield': self.inputs['endfield']}
        for path in self.targets.values():
            path.parent.mkdir()
            path.touch()

    def row(self, game, **changes):
        path = self.targets[game]
        return dict(dict(pid=123, created=4560, path=str(path), name=path.name, window=789,
                         command=f'"{path}"'), **changes)

    def test_each_entry_when_absent_and_launch_without_arguments(self):
        for game, source in self.inputs.items():
            with self.subTest(game=game), patch.object(upstream, '_processes', return_value=[]) as query, \
                    patch.object(upstream.time, 'sleep'), patch.object(os, 'startfile') as start:
                inspection = upstream.inspect(game, str(source))
                self.assertEqual(inspection, upstream.Inspection(self.targets[game]))
                self.assertEqual(query.call_count, 2)
                if game in ('arknights', 'endfield'):
                    query.assert_called_with(names=(self.targets[game].name,))
                upstream.launch(game, inspection.executable)
                start.assert_called_once_with(str(self.targets[game]), 'runas' if game in ('starrail', 'zzz') else 'open',
                                              '', str(self.targets[game].parent))

    def test_running_main_window_for_each_install(self):
        for game, source in self.inputs.items():
            with self.subTest(game=game), patch.object(upstream, '_processes', return_value=[self.row(game)]):
                self.assertEqual(upstream.inspect(game, str(source)),
                                 upstream.Inspection(self.targets[game], 789, 123, 4560))

    def test_update_handoff_rescans_and_observes_new_m9a_process(self):
        new = self.row('1999', pid=321, created=9870)
        with patch.object(upstream, '_processes', side_effect=[[], [new]]), patch.object(upstream.time, 'sleep'):
            self.assertEqual(upstream.inspect('1999', str(self.inputs['1999'])).pid, 321)
        renamed = self.targets['1999'].with_suffix('.exe.202611121510.0.backupMFA')
        for name in (renamed.name, self.targets['1999'].name):
            with patch.object(upstream, '_processes', return_value=[
                    self.row('1999', name=name, path=str(renamed)), new]):
                self.assertEqual(upstream.inspect('1999', str(self.inputs['1999'])).pid, 321)

    def test_missing_window_wrong_path_missing_creation_and_ambiguous_windows(self):
        for game, source in self.inputs.items():
            cases = [[self.row(game, window=0)],
                     [self.row(game, path=str(source.parent / 'other' / self.targets[game].name))],
                     [self.row(game, created=None)], [self.row(game, path=None)],
                     [self.row(game), self.row(game, pid=321)]]
            for rows in cases:
                with self.subTest(game=game, rows=rows), patch.object(upstream, '_processes', return_value=rows):
                    result = upstream.inspect(game, str(source))
                    self.assertEqual(result.pid, 0)
                    self.assertTrue(result.reason)

    def test_cli_workers_are_not_gui_windows(self):
        cases = {
            '1999': self.row('1999', name='python.exe', path=str(self.inputs['1999'].parent / 'python/python.exe'),
                             command='python agent/main.py'),
            'starrail': self.row('starrail', name='March7th Assistant.exe',
                                 path=str(self.targets['starrail'].with_name('March7th Assistant.exe'))),
            'zzz': self.row('zzz', command=f'"{self.targets["zzz"]}" -o --instance 1'),
        }
        for game, row in cases.items():
            with self.subTest(game=game), patch.object(upstream, '_processes', return_value=[row]):
                result = upstream.inspect(game, str(self.inputs[game]))
                self.assertEqual(result.pid, 0)
                self.assertTrue(result.reason)

    def test_missing_path_does_not_query_or_launch(self):
        with patch.object(upstream, '_processes') as query:
            for game, target in self.targets.items():
                target.unlink()
                with self.subTest(game=game), self.assertRaisesRegex(FileNotFoundError, '找不到上游'):
                    upstream.inspect(game, str(self.inputs[game]))
            query.assert_not_called()

    def test_process_query_failure_and_launch_errors_are_explicit(self):
        with patch.object(subprocess, 'run', return_value=Mock(returncode=1)):
            with self.assertRaisesRegex(RuntimeError, '无法读取上游进程'):
                upstream.inspect('1999', str(self.inputs['1999']))
        for error, message in ((PermissionError(13, '拒绝访问'), '拒绝访问'),
                               (ctypes.WinError(1223), '取消 Windows 权限确认')):
            with patch.object(os, 'startfile', side_effect=error) as start:
                with self.assertRaisesRegex(RuntimeError, message):
                    upstream.launch('starrail', self.targets['starrail'])
                self.assertEqual(start.call_count, 1)

    def test_native_activation_rechecks_identity_and_window_owner(self):
        target = upstream.Inspection(self.targets['starrail'], 789, 123, 4560)
        kernel, user = Mock(), Mock()
        error_cases = ('path', 'created', 'owner', 'exited', 'console', 'foreground', None)
        for mismatch in error_cases:
            with self.subTest(mismatch=mismatch):
                kernel.reset_mock()
                user.reset_mock()
                kernel.OpenProcess.return_value = 555
                kernel.WaitForSingleObject.return_value = 0 if mismatch == 'exited' else 258

                def image(_, flags, buf, size):
                    buf.value = str(self.targets['1999'] if mismatch == 'path' else target.executable)
                    return True

                def timestamps(_, created, exited, kernel_time, user_time):
                    ctypes.cast(created, ctypes.POINTER(w.FILETIME)).contents.dwLowDateTime = (
                        target.created + (700 if mismatch == 'created' else 7))
                    return True

                def owner(_, out):
                    ctypes.cast(out, ctypes.POINTER(w.DWORD)).contents.value = target.pid + (mismatch == 'owner')
                    return 1

                def window_class(_, buf, length):
                    buf.value = 'ConsoleWindowClass' if mismatch == 'console' else 'QtWindow'
                    return len(buf.value)

                kernel.QueryFullProcessImageNameW.side_effect = image
                kernel.GetProcessTimes.side_effect = timestamps
                user.GetWindowThreadProcessId.side_effect = owner
                user.GetClassNameW.side_effect = window_class
                user.IsIconic.return_value = True
                user.ShowWindowAsync.return_value = True
                user.GetForegroundWindow.return_value = 0
                user.SetForegroundWindow.return_value = mismatch != 'foreground'
                with patch.object(ctypes, 'WinDLL', side_effect=[kernel, user]):
                    if mismatch:
                        with self.assertRaises(RuntimeError):
                            upstream.activate(target)
                    else:
                        upstream.activate(target)
                kernel.CloseHandle.assert_called_once_with(555)
                if not mismatch or mismatch == 'foreground':
                    user.ShowWindowAsync.assert_called_once_with(target.window, 9)
                    user.SetForegroundWindow.assert_called_once_with(target.window)
                else:
                    user.SetForegroundWindow.assert_not_called()


class UpstreamButtonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = {'arknights': str(self.root / 'MAAA' / 'MAA.exe'),
                      'endfield': str(self.root / 'MaaEnd' / 'MaaEnd.exe')}
        (self.root / 'launch_only_upstream.json').write_text(json.dumps(self.paths), encoding='utf-8')
        with patch.object(MainWindow, 'refresh_today'), patch.object(MainWindow, 'refresh_m9a_today'):
            self.window = MainWindow(settings_path=self.root / 'settings.json')
            with patch.object(self.window.session, 'history'):
                APP.processEvents()
        self.addCleanup(self.window.deleteLater)
        for session in (self.window.session, self.window.m9a_session, self.window.zzz_session):
            self.addCleanup(session.shutdown)
        self.addCleanup(self.window.upstream_pool.shutdown)
        self.warning = Mock()
        blocker = patch('ui.window.QMessageBox.exec', lambda dialog: self.warning(dialog))
        blocker.start()
        self.addCleanup(blocker.stop)

    def wait(self):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            APP.processEvents()
            if not self.window.upstream_pending:
                return
            time.sleep(.005)
        self.fail('打开上游后台检查未结束')

    def test_buttons_dispatch_without_touching_execution_history_or_progress(self):
        w = self.window
        buttons = w.upstream_buttons
        self.assertEqual(set(buttons), {'1999', 'starrail', 'zzz', *self.paths})
        sessions = (w.session, w.m9a_session, w.zzz_session)
        before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        progress = (w.today_results['1999'][0].text(), w.today_results['zzz'][0].text(), w.overview_results['starrail'][1].text())
        target = upstream.Inspection(self.root / 'fixture.exe')
        with patch.object(upstream, 'inspect', return_value=target) as inspect, patch.object(upstream, 'launch') as start:
            for index, (game, button) in enumerate(buttons.items(), 1):
                self.assertEqual(button.text(), '打开上游')
                button.click()
                button.click()  # 后台核验期间合并重复点击。
                self.wait()
                self.assertIn('已提交打开', w.library_message.text())
                inspect.assert_called_with(game, self.paths.get(game, w._upstream_path(game)))
                self.assertEqual(inspect.call_count, index * 2 - 1)
                start.assert_called_with(game, target.executable)
                button.click()  # Windows 尚未列出启动中的进程。
                self.wait()
                self.assertIn('等待上游窗口', self.warning.call_args.args[0].text())
                self.assertEqual(start.call_count, index)
        self.assertEqual({p: p.read_bytes() for p in self.root.rglob('*')
                          if p.is_file() and p != w.open_timing_path}, before)
        records = [json.loads(line) for line in w.open_timing_path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual([r['game'] for r in records], [game for game in buttons for _ in range(2)])
        self.assertEqual([r['result'] for r in records], ['submitted', 'duplicate_suppressed'] * 5)
        self.assertEqual((w.today_results['1999'][0].text(), w.today_results['zzz'][0].text(), w.overview_results['starrail'][1].text()), progress)
        self.assertTrue(all(not session.busy for session in sessions))

    def test_all_games_activate_existing_window_during_execution_but_do_not_start(self):
        w = self.window
        for game, session in {'1999': w.m9a_session, 'starrail': w.session, 'zzz': w.zzz_session}.items():
            with self.subTest(game=game):
                session.busy = True
                target = upstream.Inspection(self.root / 'fixture.exe', 789, 123, 4560)
                with patch.object(upstream, 'inspect', side_effect=[target, upstream.Inspection(target.executable)]), \
                        patch.object(upstream, 'activate') as activate, patch.object(upstream, 'launch') as start:
                    w.detail_upstream_buttons[game].click()
                    self.wait()
                    activate.assert_called_once_with(target)
                    w.upstream_buttons[game].click()
                    self.wait()
                    start.assert_not_called()
                    self.assertIn('执行或会话保护', self.warning.call_args.args[0].text())
                self.assertTrue(session.busy)
                session.busy = False

    def test_disk_protection_prevents_launch_after_window_restart(self):
        w = self.window
        target = upstream.Inspection(self.root / 'upstream' / 'fixture.exe')
        locks = {'1999': w.m9a_session.store / 'active.json',
                 'starrail': target.executable.parent / 'logs/runs/active.json',
                 'zzz': w.zzz_session.cli.lock}
        with patch.object(upstream, 'inspect', return_value=target), patch.object(upstream, 'launch') as start:
            for game, lock in locks.items():
                with self.subTest(game=game):
                    lock.parent.mkdir(parents=True, exist_ok=True)
                    lock.write_bytes(b'fixture')
                    w.upstream_buttons[game].click()
                    self.wait()
                    self.assertIn('执行或会话保护', self.warning.call_args.args[0].text())
                    self.assertEqual(lock.read_bytes(), b'fixture')
            start.assert_not_called()

    def test_failed_activation_or_related_process_without_window_never_launches(self):
        w = self.window
        target = upstream.Inspection(self.root / 'fixture.exe', 789, 123, 4560)
        blocked = upstream.Inspection(target.executable, reason='PID 123 尚未找到可核验的主窗口')
        with patch.object(upstream, 'inspect', side_effect=[target, blocked]), \
                patch.object(upstream, 'activate', side_effect=RuntimeError('Windows 未允许切到前台')) as activate, \
                patch.object(upstream, 'launch') as launch:
            for message in ('Windows 未允许切到前台', blocked.reason):
                w.upstream_buttons['zzz'].click()
                self.wait()
                dialog = self.warning.call_args.args[0]
                self.assertEqual(dialog.windowTitle(), '无法打开上游')
                self.assertEqual(dialog.text(), message)
                self.assertEqual(dialog.defaultButton().text(), '确定')
                self.assertIs(dialog.escapeButton(), dialog.defaultButton())
                self.assertFalse(dialog.iconPixmap().isNull())
                dialog.show()
                image = dialog.grab().toImage()
                self.assertEqual(image.pixelColor(3, image.height() // 2).name(), '#202e3d')
                dialog.close()
            launch.assert_not_called()
            activate.assert_called_once_with(target)
