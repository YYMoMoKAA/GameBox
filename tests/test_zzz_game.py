"""Offline checks for the ZZZ game button, result and launch protections."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from config import save_zzz_settings
from games import pc_game, upstream_gui, zzz_support as zzz, zzz_cli, zzz_game
from ui.window import MainWindow


APP = QApplication.instance() or QApplication([])


class ZZZGameTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.python = self.root / 'conda/python.exe'
        self.path = self.root / 'HoYoPlay/ZenlessZoneZero Game' / zzz_cli.GAME_EXE
        for path in (self.root / zzz_cli.EXE, self.python, self.path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        for owner, name, options in ((zzz, 'read_game_path', dict(return_value=str(self.path))),
                                     (upstream_gui, '_processes', dict(return_value=[])),
                                     (pc_game.subprocess, 'Popen', dict(return_value=Mock(pid=123, poll=Mock(return_value=None))))):
            fixture = patch.object(owner, name, **options)
            setattr(self, name, fixture.start())
            self.addCleanup(fixture.stop)

    def row(self, **changes):
        return dict(dict(name=zzz_cli.GAME_EXE, path=str(self.path), pid=123, created=456, window=789), **changes)

    def prepare(self, *, protected=lambda: False, **kwargs):
        return zzz_game.prepare(str(self.root), str(self.python), protected=protected, progress=Mock(), **kwargs)

    def test_cold_launch_requires_own_process_and_window(self):
        self._processes.side_effect = [[], [], [self.row(window=0)], [self.row()]]
        with patch.object(pc_game.time, 'sleep'):
            self.assertEqual(self.prepare(), (upstream_gui.Inspection(self.path, 789, 123, 456), '绝区零游戏窗口已打开'))
        self.Popen.assert_called_once_with([str(self.path)], cwd=self.path.parent)
        self.assertEqual(self.read_game_path.call_count, 2)
        self.read_game_path.assert_called_with(self.root)

    def test_reuses_verified_window_with_worker_or_protection_present(self):
        for worker in ([], [self.row(name=zzz_cli.EXE)]):
            with self.subTest(worker=worker):
                self._processes.return_value = [self.row(pid=888), *worker]
                window, _ = self.prepare(protected=lambda: True)
                self.assertEqual(window.pid, 888)
        self.Popen.assert_not_called()

    def test_only_game_image_is_eligible_for_reuse(self):
        for row, message in ((self.row(path=None), '身份无法核实'),
                             (self.row(path=str(self.root / zzz_cli.GAME_EXE)), '身份无法核实'),
                             (self.row(window=0), '窗口尚不可用'),
                             (self.row(name=zzz_cli.EXE), '执行占用'),
                             (self.row(name='python.exe', path=str(self.python)), '执行占用')):
            with self.subTest(row=row), self.assertRaisesRegex(RuntimeError, message):
                self._processes.return_value = [row]
                self.prepare()
        self.Popen.assert_not_called()

    def test_uses_changed_path_on_next_click_and_reports_invalid_install(self):
        next_path = self.root / 'Moved' / zzz_cli.GAME_EXE
        self.read_game_path.return_value = str(next_path)
        with self.assertRaisesRegex(FileNotFoundError, 'HoYoPlay'):
            self.prepare()
        next_path.parent.mkdir()
        next_path.touch()
        self._processes.return_value = [self.row(path=str(next_path))]
        self.assertEqual(self.prepare()[0].executable, next_path)
        self.Popen.assert_not_called()

    def test_protection_or_path_change_before_dispatch_blocks_cold_launch(self):
        with self.assertRaisesRegex(RuntimeError, '启动前发现'):
            self.prepare(protected=Mock(side_effect=[False, True]))
        next_path = self.root / 'Moved' / zzz_cli.GAME_EXE
        next_path.parent.mkdir()
        next_path.touch()
        self.read_game_path.side_effect = [str(self.path), str(next_path)]
        with self.assertRaisesRegex(RuntimeError, '路径已变化'):
            self.prepare()
        self.Popen.assert_not_called()

    def test_launcher_window_during_wait_is_not_game_success(self):
        self._processes.side_effect = [[], [], [self.row(name='launcher.exe')]]
        with patch.object(pc_game.time, 'monotonic', side_effect=[0, 0, 1, 1]), patch.object(pc_game.time, 'sleep'):
            with self.assertRaisesRegex(TimeoutError, '等待绝区零主窗口超时'):
                self.prepare(timeout=1)
        self.Popen.assert_called_once_with([str(self.path)], cwd=self.path.parent)
        self.Popen.return_value.terminate.assert_not_called()


class ZZZGameButtonTests(unittest.TestCase):
    def test_path_reader_only_queries_instance_one_account_yaml(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            output = json.dumps('configured client').encode()
            with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, output)) as run:
                self.assertEqual(zzz.read_game_path(root), 'configured client')
            self.assertIn('config/01/game_account.yml', run.call_args.args[0][-2])
            self.assertNotIn('_group.yml', run.call_args.args[0][-2])
            self.assertEqual(run.call_args.args[0][-1], str(root))

    def test_async_button_reuses_shared_activation_and_does_not_write_daily_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            zzz_root, python = str(root / 'OneDragon'), str(root / 'env/python.exe')
            save_zzz_settings(zzz_root, python, path=root / 'zzz_settings.json')
            with patch.object(MainWindow, 'refresh_today'), patch.object(MainWindow, 'refresh_m9a_today'):
                window = MainWindow(settings_path=root / 'settings.json')
                self.addCleanup(window.deleteLater)
                with patch.object(window.session, 'history'):
                    APP.processEvents()
            button = window.game_open_buttons['zzz']
            started, release = Event(), Event()
            target = upstream_gui.Inspection(root / zzz_cli.GAME_EXE, 789, 123, 456)
            before = {file: file.read_bytes() for file in root.rglob('*') if file.is_file()}
            daily = (window.today_results['zzz'][0].text(), window.zzz_session.cli.record)

            def prepare(path, interpreter, *, protected, progress):
                self.assertEqual((path, interpreter), (zzz_root, python))
                self.assertTrue(protected())
                progress('等待绝区零游戏窗口出现')
                started.set()
                self.assertTrue(release.wait(2))
                return target, '已切换到正在运行的绝区零'

            window.zzz_session.busy = True
            try:
                with patch.object(zzz_game, 'prepare', side_effect=prepare) as work, \
                        patch.object(upstream_gui, 'activate') as activate:
                    button.click()
                    self.assertTrue(started.wait(1))
                    APP.processEvents()
                    self.assertIn('等待绝区零', window.game_open_messages['zzz'][0])
                    window.open_game('zzz')
                    self.assertFalse(button.isEnabled())
                    release.set()
                    deadline = time.monotonic() + 2
                    while window.game_open_pending and time.monotonic() < deadline:
                        APP.processEvents()
                        time.sleep(.005)
                    work.assert_called_once()
                    activate.assert_called_once_with(target, restore_hidden=False)
                    self.assertIn('已切换', window.game_open_messages['zzz'][0])
                    self.assertTrue(button.isEnabled())
            finally:
                release.set()
                window.upstream_pool.shutdown()
                for session in (window.session, window.m9a_session, window.zzz_session):
                    session.shutdown()
            self.assertEqual((window.today_results['zzz'][0].text(), window.zzz_session.cli.record), daily)
            self.assertEqual({file: file.read_bytes() for file in root.rglob('*') if file.is_file() and file != window.open_timing_path}, before)
