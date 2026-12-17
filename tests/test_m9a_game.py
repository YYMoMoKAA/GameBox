"""Offline 1999 launch checks with saved settings, simulated MuMu and Android."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication

from config import save_m9a_settings
from games import m9a_game as game, mumu, upstream_gui
from ui.window import MainWindow


APP = QApplication.instance() or QApplication([])
PACKAGE = game.PACKAGE
HOME_RECORD = 'ActivityRecord{abc u0 com.mumu.launcher/.Home t1}'
GAME_RECORD = f'ActivityRecord{{def u0 {PACKAGE}/.Game t42}}'
HOME = f'    Hist #0: {HOME_RECORD}\n    Resumed: {HOME_RECORD}\n'
BACKGROUND = f'  * Hist #0: {GAME_RECORD}\n' + HOME
FOREGROUND = f'    Hist #0: {GAME_RECORD}\n    Resumed: {GAME_RECORD}\n'


def reply(stdout='', code=0, stderr=b''):
    return subprocess.CompletedProcess([], code, stdout.encode(), stderr)


class OpenGameTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.exe = root / 'm9a/m9a.exe'
        profile = self.exe.parent / 'config/instances/default.json'
        profile.parent.mkdir(parents=True)
        self.exe.touch()
        (self.exe.parent / 'interface.json').write_text(json.dumps(dict(
            name='m9a', interface_version=2, controller=[dict(name='adb', type='adb')])))
        self.manager = root / 'MuMu/shell/MuMuManager.exe'
        self.manager.parent.mkdir(parents=True)
        self.manager.touch()
        self.adb = self.manager.with_name('adb.exe')
        self.adb.touch()
        self.serial = '127.0.0.1:16384'
        profile.write_text(json.dumps(dict(CurrentControllerName='adb',
            AdbDevice=dict(AdbSerial=self.serial, AdbPath=str(self.adb)))))
        self.vm = root / 'MuMu/vms/player-0/configs/vm_config.json'
        self.vm.parent.mkdir(parents=True)
        self.vm.write_text(json.dumps({'vm': {'ginstance': 'test-boot', 'nat': {
            'port_forward': {'adb': {'host_port': 16384}}}}}))
        self.info = dict(index='0', is_process_started=True, is_android_started=True,
                         error_code=0, created_timestamp=123, adb_host_ip='127.0.0.1',
                         adb_port=16384, main_wnd='00000ABC', pid=1234)
        self.image = self.manager.with_name('MuMuPlayer.exe')
        self.window = upstream_gui.Inspection(self.image, 0xABC, 1234, 34560)
        self.protected = Mock(return_value=False)
        self.progress = Mock()
        self.controls = []
        self.shell_commands = []
        self.activity = HOME
        self.activity_after_launch = FOREGROUND
        self.package = 'package:/data/app/package/base.apk'
        self.launch_reply = reply('{}')

        for target, function in [(mumu, self.manager_call), (upstream_gui, self.processes)]:
            mock = patch.object(target, '_run' if target is mumu else '_processes', side_effect=function)
            mock.start()
            self.addCleanup(mock.stop)
        shell_mock = patch.object(subprocess, 'run', side_effect=self.adb_call)
        self.adb_mock = shell_mock.start()
        self.addCleanup(shell_mock.stop)
        server = patch.object(game, '_check_adb_server')
        self.adb_server = server.start()
        self.addCleanup(server.stop)

    def manager_call(self, manager, args, timeout=10):
        self.assertEqual(manager, self.manager)
        self.assertEqual(args[1:3], ['-v', self.info['index']])
        if args[0] == 'info':
            return reply(json.dumps(self.info))
        self.controls.append(args[3:])
        if args[3:] == ['launch']:
            self.info.update(is_process_started=True, is_android_started=True)
            return reply('{}')
        self.assertEqual(args[3:], ['app', 'launch', '--package', PACKAGE])
        self.activity = self.activity_after_launch
        if isinstance(self.launch_reply, Exception):
            raise self.launch_reply
        return self.launch_reply

    def processes(self, pid=None):
        if pid is None:
            return []
        self.assertEqual(pid, 1234)
        return [dict(pid=pid, path=str(self.image), created=34560)]

    def adb_call(self, args, **kwargs):
        self.assertEqual(args[0], str(self.adb))
        self.assertEqual(kwargs['cwd'], self.adb.parent)
        if args[1:] == ['version']:
            return reply('Android Debug Bridge version 1.0.41\r\nVersion fixture')
        end = 1 + len(game.ADB_PREFIX)
        self.assertEqual(tuple(args[1:end]), game.ADB_PREFIX)
        args = [args[0], *args[end:]]
        if args[1:] == ['connect', self.serial]:
            return reply('connected')
        self.assertEqual(args[1:3], ['-s', self.serial])
        if args[3:] == ['get-state']:
            return reply('device')
        self.assertEqual(args[3], 'shell')
        command = args[4:]
        self.shell_commands.append(command)
        if command == ['am', 'get-current-user']:
            return reply('0')
        if command == ['dumpsys', 'activity', 'activities']:
            return reply(self.activity)
        if command == ['pm', 'path', '--user', '0', PACKAGE]:
            return reply(self.package)
        if command[:3] == ['cmd', 'package', 'resolve-activity']:
            self.assertEqual(command[-1], PACKAGE)
            return reply(f'priority=0\n{PACKAGE}/.ResolvedAtRuntime')
        if command == ['pidof', PACKAGE]:
            return reply(code=1)
        self.assertEqual(command, ['am', 'task', 'focus', '42'])
        self.activity = self.activity_after_launch
        return reply('Setting focus to task 42')

    def prepare(self, **kwargs):
        return game.prepare(str(self.exe), 'default', protected=self.protected, progress=self.progress, **kwargs)

    def test_cold_start_checks_android_and_adb_then_launches_exact_package(self):
        self.info.update(is_process_started=False, is_android_started=False)
        self.assertEqual(self.prepare(), (self.window, '游戏已打开'))
        self.assertEqual(self.controls, [['launch'], ['app', 'launch', '--package', PACKAGE]])
        self.assertTrue(any(c.args[0].startswith('等待 MuMu') for c in self.progress.call_args_list))

    def test_running_instance_launches_only_game(self):
        self.assertEqual(self.prepare()[0], self.window)
        self.assertEqual(self.controls, [['app', 'launch', '--package', PACKAGE]])

    def test_already_in_front_reuses_without_launch(self):
        self.activity = FOREGROUND
        self.assertEqual(self.prepare(), (self.window, '已切换到正在运行的游戏'))
        self.assertEqual(self.controls, [])
        self.assertNotIn(['am', 'task', 'focus', '42'], self.shell_commands)

    def test_background_reuses_android_task_instead_of_relaunching(self):
        self.activity = BACKGROUND
        self.assertEqual(self.prepare(), (self.window, '已恢复原游戏任务'))
        self.assertIn(['am', 'task', 'focus', '42'], self.shell_commands)
        self.assertEqual(self.controls, [])

    def test_background_focus_does_not_accept_another_task(self):
        self.activity = BACKGROUND
        self.activity_after_launch = FOREGROUND.replace(' t42}', ' t43}')
        with self.assertRaisesRegex(RuntimeError, '任务身份不同'):
            self.prepare()
        self.assertEqual(self.controls, [])

    def test_running_without_verifiable_task_is_not_started_again(self):
        self.adb_mock.side_effect = lambda args, **kwargs: (
            reply('999') if args[-2:] == ['pidof', PACKAGE] else self.adb_call(args, **kwargs))
        with self.assertRaisesRegex(RuntimeError, '游戏进程已存在'):
            self.prepare()
        self.assertEqual(self.controls, [])

    def test_missing_package_and_unrecognized_activity_are_blocked(self):
        self.package = ''
        with self.assertRaisesRegex(RuntimeError, '未找到 1999 安装包'):
            self.prepare()
        self.activity = 'unexpected dump'
        with self.assertRaisesRegex(RuntimeError, '无法核实 Android 当前前台'):
            self.prepare()
        self.assertEqual(self.controls, [])

    def test_wrong_device_and_missing_manager_have_specific_reasons(self):
        self.info['adb_port'] = 16385
        with self.assertRaisesRegex(ValueError, 'ADB 地址.*不匹配'):
            self.prepare()
        self.vm.parent.rename(self.vm.parent.with_name('old_configs'))
        with self.assertRaisesRegex(ValueError, '未匹配唯一 MuMu 实例'):
            self.prepare()
        self.manager.unlink()
        with self.assertRaisesRegex(ValueError, 'MuMuManager.exe 不存在'):
            self.prepare()
        self.assertEqual([c.args[0][1:] for c in self.adb_mock.call_args_list], [['version']])
        self.assertEqual(self.controls, [])

    def test_command_failures_timeout_and_missing_foreground_never_retry(self):
        for response, reason in ((reply(code=2), '退出码 2'), (reply('{"errcode":-201}'), 'errcode=-201'),
                                 (subprocess.TimeoutExpired('app launch', 10), '启动命令超时'),
                                 (reply('{}'), '进入 Android 前台超时')):
            self.activity = self.activity_after_launch = HOME
            self.controls.clear()
            self.launch_reply = response
            with self.subTest(reason=reason), self.assertRaisesRegex(
                    (RuntimeError, TimeoutError, subprocess.TimeoutExpired), reason):
                self.prepare(app_timeout=0)
            self.assertEqual(self.controls, [['app', 'launch', '--package', PACKAGE]])

    def test_android_wait_and_failed_adb_prevent_app_launch(self):
        for ready in (False, True):
            now = [0.0]
            self.info['is_android_started'] = ready
            self.adb_mock.reset_mock()
            self.adb_mock.side_effect = lambda args, **kw: (
                self.adb_call(args, **kw) if args[1:] == ['version'] else reply(code=1, stderr=b'connection refused'))
            with self.subTest(android_ready=ready), patch.object(time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(time, 'sleep', side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds)):
                with self.assertRaisesRegex(TimeoutError, 'ADB.*未在线' if ready else 'Android 尚未就绪'):
                    self.prepare()
            self.assertEqual(self.adb_mock.call_count > 1, ready)
            self.assertEqual(self.controls, [])

    def test_protected_uses_existing_adb_without_connect_or_app_commands(self):
        self.protected.return_value = True
        with patch.object(game, '_existing_adb_dump', side_effect=[FOREGROUND, BACKGROUND]) as dump:
            self.assertEqual(self.prepare()[0], self.window)
            with self.assertRaisesRegex(RuntimeError, '只能切换已经显示游戏'):
                self.prepare()
            dump.assert_called_with(self.serial)
        self.info['is_android_started'] = False
        with self.assertRaisesRegex(RuntimeError, '尚未就绪'):
            self.prepare()
        self.assertEqual(self.controls, [])
        self.adb_mock.assert_not_called()

    def test_protection_appearing_before_dispatch_blocks_changes(self):
        def when_ready(message):
            if '正在核对 1999 安装' in message:
                self.protected.return_value = True
        self.progress.side_effect = when_ready
        with self.assertRaisesRegex(RuntimeError, '会话保护'):
            self.prepare()
        self.assertEqual(self.controls, [])

    def test_incompatible_adb_server_blocks_mutations(self):
        self.info['is_process_started'] = self.info['is_android_started'] = False
        self.adb_server.side_effect = RuntimeError('ADB 版本不匹配')
        with self.assertRaisesRegex(RuntimeError, 'ADB 版本不匹配'):
            self.prepare()
        self.adb_server.assert_called_once_with(41)
        self.assertEqual(self.controls, [])

    def test_process_path_creation_and_window_are_verified(self):
        self.activity = FOREGROUND
        for image, created in ((self.image.with_name('other.exe'), 34560), (self.image, None)):
            with self.subTest(image=image, created=created), patch.object(upstream_gui, '_processes',
                    side_effect=lambda pid=None: [dict(pid=pid, path=str(image), created=created)] if pid else []):
                with self.assertRaisesRegex(RuntimeError, '窗口进程路径、PID 或创建时间'):
                    self.prepare()
        self.info['main_wnd'] = '00000000'
        with self.assertRaisesRegex(RuntimeError, '主窗口'):
            self.prepare()

    def test_existing_adb_protocol_only_queries_selected_transport(self):
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.makefile.return_value = io.BytesIO(b'OKAYOKAY' + FOREGROUND.encode())
        with patch.object(game.socket, 'create_connection', return_value=sock):
            self.assertEqual(game._existing_adb_dump(self.serial), FOREGROUND)
        payloads = [c.args[0] for c in sock.sendall.call_args_list]
        self.assertEqual([x[4:] for x in payloads], [f'host:transport:{self.serial}'.encode(),
                                                     b'shell:dumpsys activity activities'])
        self.assertTrue(all(int(x[:4], 16) == len(x[4:]) for x in payloads))


class AdbServerTests(unittest.TestCase):
    def test_existing_server_is_only_queried_and_mismatch_is_rejected(self):
        for version, compatible in ((b'0029', True), (b'0028', False)):
            sock = MagicMock()
            sock.__enter__.return_value = sock
            sock.makefile.return_value = io.BytesIO(b'OKAY0004' + version)
            with self.subTest(version=version), patch.object(game.socket, 'create_connection', return_value=sock):
                if compatible:
                    game._check_adb_server(41)
                else:
                    with self.assertRaisesRegex(RuntimeError, '版本不匹配'):
                        game._check_adb_server(41)
            sock.sendall.assert_called_once_with(b'000chost:version')


class OpenGameButtonTests(unittest.TestCase):
    def test_async_duplicate_guard_saved_path_and_no_daily_writes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'settings.json'
            exe = root / 'saved-m9a/m9a.exe'
            save_m9a_settings(str(exe), 'test-instance', root / 'm9a_settings.json')
            with patch.object(MainWindow, 'refresh_today'), patch.object(MainWindow, 'refresh_m9a_today'):
                window = MainWindow(settings_path=path)
                self.addCleanup(window.deleteLater)
                with patch.object(window.session, 'history'):
                    APP.processEvents()
            before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
            old_progress = window.today_results['1999'][0].text()
            button = window.game_open_buttons['1999']
            self.assertEqual(button.text(), '打开游戏')
            target = upstream_gui.Inspection(root / 'MuMuPlayer.exe', 0xABC, 1234, 34560)
            complete = Event()
            started = Event()
            lock = window.m9a_session.store / 'active.json'

            def prepare(executable, instance, *, protected, progress):
                self.assertEqual((executable, instance), (str(exe), 'test-instance'))
                self.assertFalse(protected())
                started.set()
                progress('等待 ADB')
                self.assertTrue(complete.wait(2))
                self.assertTrue(protected())
                return target, '已切换到正在运行的游戏'

            try:
                with patch.object(game, 'prepare', side_effect=prepare) as work, \
                        patch.object(upstream_gui, 'activate') as activate, \
                        patch.object(window.session, 'start') as daily:
                    button.click()
                    self.assertTrue(started.wait(1))
                    APP.processEvents()
                    self.assertIn('等待 ADB', window.game_open_messages['1999'][0])
                    window.open_game('1999')
                    window.start_task()
                    daily.assert_not_called()
                    self.assertFalse(button.isEnabled())
                    lock.parent.mkdir()
                    lock.touch()
                    complete.set()
                    deadline = time.monotonic() + 2
                    while window.game_open_pending and time.monotonic() < deadline:
                        APP.processEvents()
                        time.sleep(.005)
                    work.assert_called_once()
                    activate.assert_called_once_with(target, restore_hidden=True)
                    self.assertIn('已切换', window.game_open_messages['1999'][0])
                    self.assertTrue(button.isEnabled())
                    self.assertTrue(lock.is_file())
            finally:
                complete.set()
                window.upstream_pool.shutdown()
                for session in (window.session, window.m9a_session, window.zzz_session):
                    session.shutdown()
            self.assertEqual(window.today_results['1999'][0].text(), old_progress)
            self.assertEqual({p: p.read_bytes() for p in root.rglob('*') if p.is_file() and p not in (lock, window.open_timing_path)}, before)
