"""Offline coverage for the Star Rail game button and its independent launch path."""
import os
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from config import save_settings
from games import pc_game, starrail_game as game, upstream_gui
from ui.window import MainWindow


APP = QApplication.instance() or QApplication([])


class StarRailGameTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.cli = self.root / 'March7th/m7a.exe'
        version = self.cli.parent / 'assets/config/version.txt'
        version.parent.mkdir(parents=True)
        version.write_text('v2026.11.8', encoding='utf-8')
        self.cli.touch()
        self.path = self.root / 'HoYoPlay/Star Rail Game/StarRail.exe'
        self.path.parent.mkdir(parents=True)
        self.path.touch()
        self.config = self.cli.with_name('config.yaml')
        self.values = f"game_path: '{self.path}' # comment\ngame_launch_method: direct\ncloud_game_enable: False\n"
        self.config.write_text(self.values, encoding='utf-8-sig')
        process = patch.object(pc_game.subprocess, 'Popen')
        self.launch = process.start()
        self.addCleanup(process.stop)
        self.launch.return_value = Mock(pid=123, poll=Mock(return_value=None))
        query = patch.object(upstream_gui, '_processes')
        self.query = query.start()
        self.addCleanup(query.stop)
        self.progress = Mock()

    def row(self, **updates):
        return dict(dict(name='StarRail.exe', pid=123, path=str(self.path),
                         window=456, created=789), **updates)

    def prepare(self, *, protected=lambda: False, **kwargs):
        return game.prepare(str(self.cli), protected=protected, progress=self.progress, **kwargs)

    def test_cold_launch_uses_one_exe_with_no_parameters_and_waits_for_window(self):
        self.query.side_effect = [[], [], [self.row(window=0)], [self.row()]]
        with patch.object(pc_game.time, 'sleep'):
            window, message = self.prepare()
        self.assertEqual(window, upstream_gui.Inspection(self.path, 456, 123, 789))
        self.assertEqual(message, '崩铁游戏窗口已打开')
        self.launch.assert_called_once_with([str(self.path)], cwd=self.path.parent)
        self.assertIn('等待崩铁游戏窗口出现', [call.args[0] for call in self.progress.call_args_list])

    def test_existing_manual_or_assistant_game_is_reused_even_with_execution_protection(self):
        for command in (None, f'"{self.path}"'):
            with self.subTest(command=command):
                self.query.return_value = [self.row(pid=555, command=command)]
                window, _ = self.prepare(protected=lambda: True)
                self.assertEqual(window.pid, 555)
        self.launch.assert_not_called()

    def test_late_existing_game_is_reused_without_launching(self):
        self.query.side_effect = [[], [self.row(pid=777)]]
        self.assertEqual(self.prepare()[0].pid, 777)
        self.launch.assert_not_called()

    def test_ambiguous_identity_or_no_window_does_not_launch_again(self):
        cases = ([self.row(path=None)], [self.row(path=str(self.root / 'other/StarRail.exe'))],
                 [self.row(created=None)], [self.row(window=0)], [self.row(), self.row(pid=234)])
        for rows in cases:
            with self.subTest(rows=rows):
                self.query.return_value = rows
                with self.assertRaises(RuntimeError):
                    self.prepare()
        self.launch.assert_not_called()

    def test_missing_game_and_duplicate_config_report_reason_before_launch(self):
        self.path.unlink()
        with self.assertRaisesRegex(FileNotFoundError, 'HoYoPlay'):
            self.prepare()
        self.path.touch()
        self.config.write_text(self.values + f'game_path: {self.path}\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'game_path 重复'):
            self.prepare()
        self.query.assert_not_called()
        self.launch.assert_not_called()

    def test_launcher_update_mode_epic_and_cloud_do_not_fall_through_to_direct(self):
        self.query.return_value = []
        for replacement, suffix, reason in (('direct', 'update_via_launcher: true\n', '启动器更新'),
                                            ('epic', '', '专用启动'), ('direct', '', '云崩铁')):
            with self.subTest(replacement=replacement, reason=reason):
                config = self.values.replace('direct', replacement) + suffix
                if reason == '云崩铁':
                    config = config.replace('False', 'true')
                self.config.write_text(config, encoding='utf-8')
                with self.assertRaisesRegex((RuntimeError, ValueError), reason):
                    self.prepare()
        self.launch.assert_not_called()

    def test_launch_failure_early_exit_and_timeout_are_not_success(self):
        self.query.return_value = []
        self.launch.side_effect = PermissionError('access denied')
        with self.assertRaisesRegex(RuntimeError, 'HoYoPlay'):
            self.prepare()
        self.launch.side_effect = None
        self.launch.return_value.poll.return_value = 0
        with self.assertRaisesRegex(RuntimeError, '窗口出现前退出'):
            self.prepare()
        self.launch.return_value.poll.return_value = None
        with self.assertRaisesRegex(TimeoutError, '等待崩铁主窗口超时'):
            self.prepare(timeout=0)
        self.assertEqual(self.launch.call_count, 3)
        self.launch.return_value.terminate.assert_not_called()
        self.launch.return_value.kill.assert_not_called()

    def test_required_elevation_reports_how_to_launch_without_retry(self):
        self.query.return_value = []
        error = OSError('elevation required')
        error.winerror = 740
        self.launch.side_effect = error
        with self.assertRaisesRegex(RuntimeError, '要求管理员权限'):
            self.prepare()
        self.launch.assert_called_once()

    def test_wrong_pid_after_launch_is_not_attributed_to_the_request(self):
        self.query.side_effect = [[], [], [self.row(pid=234)]]
        with self.assertRaisesRegex(RuntimeError, '进程身份无法核实'):
            self.prepare()
        self.launch.assert_called_once()

    def test_daily_worker_and_protection_block_cold_launch(self):
        self.query.return_value = [self.row(name='March7th Assistant.exe', path=None)]
        with self.assertRaisesRegex(RuntimeError, '只能切换'):
            self.prepare()
        self.query.return_value = []
        with self.assertRaisesRegex(RuntimeError, '会话保护'):
            self.prepare(protected=lambda: True)
        marker = self.cli.parent / 'logs/runs/active.json'
        marker.parent.mkdir(parents=True)
        marker.touch()
        with self.assertRaisesRegex(RuntimeError, '会话保护'):
            self.prepare()
        self.launch.assert_not_called()

    def test_protection_is_rechecked_before_dispatch(self):
        self.query.return_value = []
        with self.assertRaisesRegex(RuntimeError, '启动前发现'):
            self.prepare(protected=Mock(side_effect=[False, True]))
        self.launch.assert_not_called()


class StarRailButtonTests(unittest.TestCase):
    def test_saved_cli_recovers_async_dispatch_runs_once_and_does_not_touch_daily_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = root / 'settings.json'
            cli = str(root / 'saved-install/m7a.exe')
            save_settings(cli, path=settings)
            with patch.object(MainWindow, 'refresh_today'), patch.object(MainWindow, 'refresh_m9a_today'):
                window = MainWindow(settings_path=settings)
                self.addCleanup(window.deleteLater)
                with patch.object(window.session, 'history'):
                    APP.processEvents()
            self.assertEqual(window.saved['starrail']['cli'], cli)
            before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            target = upstream_gui.Inspection(root / 'StarRail.exe', 456, 123, 789)
            started, release = Event(), Event()
            button = window.game_open_buttons['starrail']
            window.show_detail('starrail')
            window.show()
            APP.processEvents()
            daily = (window.today_results['starrail'][0].text(), window.session.run_id, window.session.busy)
            _, footer, global_status = window.detail_status['starrail']
            initial_position = footer.mapTo(window.pages['starrail'], footer.rect().topLeft())

            def prepare(path, *, protected, progress):
                self.assertEqual(path, cli)
                self.assertFalse(protected())
                progress('等待崩铁游戏窗口出现')
                started.set()
                self.assertTrue(release.wait(2))
                return target, '崩铁游戏窗口已打开'

            try:
                with patch.object(game, 'prepare', side_effect=prepare) as work, \
                        patch.object(upstream_gui, 'activate') as activate, \
                        patch.object(window.session, 'start') as start:
                    button.click()
                    self.assertTrue(started.wait(1))
                    APP.processEvents()
                    self.assertIn('等待崩铁', footer.text())
                    self.assertEqual(global_status.text(), '待命')
                    self.assertEqual(footer.mapTo(window.pages['starrail'], footer.rect().topLeft()), initial_position)
                    window.open_game('starrail')
                    window.start_task()
                    start.assert_not_called()
                    self.assertFalse(button.isEnabled())
                    release.set()
                    deadline = time.monotonic() + 2
                    while window.game_open_pending and time.monotonic() < deadline:
                        APP.processEvents()
                        time.sleep(.005)
                    work.assert_called_once()
                    activate.assert_called_once_with(target, restore_hidden=False)
                    self.assertIn('窗口已打开', footer.text())
                    self.assertNotIn('1999', window.game_open_messages)
                    self.assertTrue(button.isEnabled())
                    window.single_active, window.session.busy = 'starrail', True
                    window.session.phase = 'running'
                    window.session.last_result = dict(state='running', terminal=False)
                    window.session.message = '正在执行日常'
                    window.update_controls()
                    window.show_open_game_status('starrail', '模拟启动失败')
                    self.assertIn('正在执行日常', footer.text())
                    self.assertIn('模拟启动失败', footer.toolTip())
                    self.assertEqual(global_status.text(), '崩铁 · 运行中')
                    window.single_active, window.session.busy = None, False
                    window.session.phase = 'finished'
                    window.session.last_result = {'daily_state': 'upstream_success'}
                    window.session.message = '日常已完成'
                    window.update_controls()
                    self.assertEqual(footer.text(), '日常已完成')
            finally:
                release.set()
                window.upstream_pool.shutdown()
                for session in (window.session, window.m9a_session, window.zzz_session):
                    session.shutdown()
            self.assertEqual((window.today_results['starrail'][0].text(), window.session.run_id, window.session.busy), daily)
            self.assertEqual({p: p.read_bytes() for p in root.rglob('*') if p.is_file() and p != window.open_timing_path}, before)
