"""M9A 离线边界测试；真实进程创建与查询默认全部禁止。"""
import json
from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
from temp_cleanup import FixtureDirectory
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPlainTextEdit, QTextEdit
from config import load_m9a_settings, save_m9a_settings
from games import m9a
from ui.m9a_session import M9ASession
from ui.window import MainWindow

APP = QApplication.instance() or QApplication([])


class M9ATests(unittest.TestCase):
    def setUp(self):
        self.temp = FixtureDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.exe = self.root / 'M9A with spaces' / 'm9a.exe'
        self.exe.parent.mkdir()
        self.exe.write_bytes(b'fixture')
        (self.exe.parent / 'interface.json').write_text(json.dumps(dict(
            name='m9a', interface_version=2, version='v4.13.1',
            controller=[dict(name='ADB', type='Adb'), dict(name='PC', type='Win32')])), encoding='utf-8')
        self.adb = self.exe.parent / 'adb tools/adb.exe'
        self.adb.parent.mkdir()
        self.adb.write_bytes(b'fixture, never executed')
        (self.adb.parent/'MuMuManager.exe').write_bytes(b'fixture manager')
        vm = self.exe.parent/'vms/player-0/configs/vm_config.json'
        vm.parent.mkdir(parents=True)
        vm.write_text(json.dumps({'vm': {'ginstance': 'fixture', 'nat': {
            'port_forward': {'adb': {'host_port': '54321'}}}}}), encoding='utf-8')
        self.real_prepare = m9a.mumu.ensure_ready
        for p in [patch('games.mumu._info', return_value=dict(index='0', created_timestamp=123,
                        is_process_started=True, is_android_started=True)),
                  patch('games.mumu.ensure_ready', return_value=dict(status='ready', launched=False,
                        index='0', serial='127.0.0.1:54321'))]:
            p.start()
            self.addCleanup(p.stop)
        self.path = self.exe.parent / 'config/instances/default.json'
        self.path.parent.mkdir(parents=True)
        self.data = dict(TaskItems=[dict(name='collect', entry='Collect', default_check=True),
            dict(name='combat', entry='Combat', default_check=True,
                 option=[dict(name='count', index=1, data={'count': '8'})]),
            dict(name='not selected', entry='Other', default_check=False)],
            CurrentTasks=['combat<|||>Combat', 'collect<|||>Collect'],
            CurrentControllerName='ADB', UseFingerprintMatching=False, AutoDetectOnConnectionFailed=True,
            AdbDevice=dict(AdbPath=str(self.adb), AdbSerial='127.0.0.1:54321'))
        self.save()
        self.store = self.root / 'requests'
        for name in ['run', 'Popen']:
            p = patch('games.m9a.subprocess.' + name, side_effect=AssertionError('真实进程禁止执行'))
            p.start()
            self.addCleanup(p.stop)
        self.real_process_probe = m9a.related_processes
        process_probe = patch('games.m9a.related_processes', return_value=[])
        process_probe.start()
        self.addCleanup(process_probe.stop)
        history = patch('ui.session.read_history', return_value=[])
        history.start()
        self.addCleanup(history.stop)
        save_m9a_settings(str(self.exe), 'default', self.root/'m9a_settings.json')
        self.session = M9ASession(store=self.store)
        self.addCleanup(self.session.shutdown)

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding='utf-8')

    def wait(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            APP.processEvents()
            if not self.session.pending:
                APP.processEvents()
                if not self.session.pending:
                    return
            time.sleep(.005)
        self.fail('后台调用未结束')

    def launch(self, process=None, *, close_mumu=True):
        process = process or Mock(pid=123, poll=Mock(return_value=None))
        with patch('games.m9a.related_processes', return_value=[]), patch(
                'games.m9a.subprocess.Popen', return_value=process) as start:
            result = m9a.start(m9a.inspect_profile(self.exe), self.store, close_mumu=close_mumu)
        return result, start

    def session_trace(self, launch):
        """当前真实日志中的生命周期格式；不含账号或任务成功横幅。"""
        when = (datetime.fromisoformat(launch.record['created_at']) + timedelta(seconds=1)).strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]
        prefix = f'[{when}][INF] [cfg=Default]'
        worker = prefix + '[inst=配置 1/default][src=Worker][op=ExecuteTaskQueue] '
        stop = prefix + '[inst=配置 1/default][src=Worker][op=StopTask] '
        jobs = [worker + '>>> 任务 队列任务开始（异步）。', worker + '>>> 任务 队列任务完成（异步）。']
        items = launch.record['selected_task_items']
        scope = [worker + f'准备执行任务队列：任务数量={len(items)}', *(
            worker + f'[任务管线合并] 任务#{i} 名称=[{item["name"]}] 入口=[{item["entry"]}] 参数=['
            for i, item in enumerate(items, 1))]
        jobs *= len(items)
        text = '\n'.join([prefix + ' 程序版本：v2.16.6-beta.1',
            prefix + ' 启动参数：数量=3，内容=[[instance, default], [autostart, ], [quit-after-run, ]]', *scope,
            worker + '>>> 任务 启动任务开始（异步）。', *jobs,
            worker + '>>> 任务 启动任务完成（异步）。',
            stop + '停止前状态：SUCCEEDED', prefix + ' 应用已关闭', ''])
        (self.store/(launch.record['request_id']+'.log')).write_text(text, encoding='utf-8')
        return text

    def test_profile_order_command_and_no_upstream_writes(self):
        before = self.path.read_bytes()
        profile = m9a.inspect_profile(self.exe)
        self.assertEqual(profile.tasks, ('combat', 'collect'))
        self.assertEqual(m9a.build_start_command(profile), [str(self.exe.resolve()),
            '--instance', 'default', '--autostart', '--quit-after-run'])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(self.store.exists())

    def test_bad_paths_ids_config_and_empty_selection(self):
        for exe, instance in [(self.root/'absent.exe', 'default'), (self.exe, '../default'),
                              (self.exe, '--autostart')]:
            with self.assertRaises(ValueError):
                m9a.inspect_profile(exe, instance)
        for change in ['empty', 'bad_check', 'bad_order', 'broken']:
            if change == 'empty':
                for t in self.data['TaskItems']:
                    t['default_check'] = False
            elif change == 'bad_check':
                self.data['TaskItems'][0]['default_check'] = 'yes'
            elif change == 'bad_order':
                self.data['TaskItems'][0]['default_check'] = True
                self.data['CurrentTasks'] = []
            self.save()
            if change == 'broken':
                self.path.write_text('{broken', encoding='utf-8')
            with self.assertRaises(ValueError):
                m9a.inspect_profile(self.exe)

    def test_config_change_blocks_before_any_launch(self):
        profile = m9a.inspect_profile(self.exe)
        self.data['TaskItems'][1]['option'][0]['data']['count'] = '99'
        self.save()
        with self.assertRaisesRegex(ValueError, '变化'):
            m9a.start(profile, self.store)

    def test_saved_connection_is_required_before_launch(self):
        profile = m9a.inspect_profile(self.exe)
        original = json.loads(self.path.read_text(encoding='utf-8'))
        cases = [dict(CurrentControllerName=None), dict(CurrentControllerName='PC'),
                 dict(AdbDevice=None), dict(AdbDevice=dict(AdbPath=str(self.adb), AdbSerial=' ')),
                 dict(AdbDevice=dict(AdbSerial='emulator-any')), dict(UseFingerprintMatching='false'),
                 dict(AdbDevice=dict(AdbPath=str(self.root/'absent'), AdbSerial='emulator-any'))]
        for change in cases:
            with self.subTest(change=change):
                self.data = dict(original, **change)
                self.save()
                with self.assertRaises(ValueError):
                    m9a.inspect_profile(self.exe)
                with self.assertRaises(ValueError):
                    m9a.start(profile, self.store)
                self.assertFalse(self.store.exists())

    def test_connection_preview_is_not_runtime_connection_evidence(self):
        self.data['AdbDevice']['AdbPath'] = 'adb tools/adb.exe'
        self.data['AdbDevice']['AdbSerial'] = 'emulator-configured-target'
        for matching in [False, True, None]:
            with self.subTest(matching=matching):
                if matching is None:
                    self.data.pop('UseFingerprintMatching', None)
                else:
                    self.data['UseFingerprintMatching'] = matching
                self.save()
                before = self.path.read_bytes()
                profile = m9a.inspect_profile(self.exe)
                self.assertIn('emulator-configured-target', profile.connection_note)
                self.assertIn('实际连接及画面未验证', profile.connection_note)
                self.assertIn('直接恢复' if matching is False else '指纹匹配', profile.connection_note)
                self.assertEqual(before, self.path.read_bytes())

    def test_connection_change_requires_new_confirmation_and_failed_query_blocks_gui(self):
        profile = m9a.inspect_profile(self.exe)
        self.data['AdbDevice']['AdbSerial'] = 'emulator-another-target'
        self.save()
        with self.assertRaisesRegex(ValueError, '变化'):
            m9a.start(profile, self.store)
        self.session.profile = profile
        self.data['AdbDevice']['AdbSerial'] = ''
        self.save()
        self.session.query(self.exe, 'default')
        self.wait()
        self.assertIsNone(self.session.profile)
        self.assertIn('地址为空', self.session.message)
        self.assertFalse(self.session.start())
        self.assertFalse(self.store.exists())

    def test_recovery_preflight_defaults_and_disabled_settings_never_launch(self):
        # 缺省值与 v2.16.4 一致；配置通过不等于设备已经连接。
        self.data.pop('AutoDetectOnConnectionFailed')
        self.save()
        self.assertFalse(m9a.inspect_profile(self.exe).start_blocker)
        for key in ['RememberAdb', 'AutoDetectOnConnectionFailed']:
            with self.subTest(key=key):
                self.data[key] = False
                self.save()
                before = self.path.read_bytes()
                profile = m9a.inspect_profile(self.exe)
                self.assertIn(key, profile.start_blocker)
                with self.assertRaisesRegex(ValueError, key):
                    m9a.start(profile, self.store)
                self.assertFalse(self.store.exists())
                self.assertEqual(before, self.path.read_bytes())
                self.data.pop(key)
        for key in ['RememberAdb', 'AutoDetectOnConnectionFailed', 'AutoConnectAfterRefresh',
                    'RetryOnDisconnected', 'AllowAdbRestart', 'AllowAdbHardRestart']:
            with self.subTest(invalid=key):
                self.data[key] = 'true'
                self.save()
                with self.assertRaisesRegex(ValueError, key):
                    m9a.inspect_profile(self.exe)
                self.data.pop(key)

    def test_gui_recovery_disabled_preserves_preview_but_blocks_start(self):
        self.data['AutoDetectOnConnectionFailed'] = False
        self.save()
        window = MainWindow(settings_path=self.root/'settings.json', m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.deleteLater)
        window.show_detail('1999')
        self.session.query(self.exe, 'default')
        self.wait()
        self.assertEqual(self.session.profile.tasks, ('combat', 'collect'))
        self.assertIn('AutoDetectOnConnectionFailed', window.m9a_status.toolTip())
        self.assertTrue(window.m9a_start.isEnabled())  # 允许重新前检，适配器仍拦截
        with patch('ui.window.QMessageBox.question') as confirmation:
            window.start_m9a()
            confirmation.assert_not_called()
        self.assertFalse(self.session.start())
        self.assertFalse(self.session.busy)
        self.assertFalse(self.store.exists())

    def test_upstream_recovery_is_single_submission_without_ready_or_retry_claim(self):
        self.data.update(AutoConnectAfterRefresh=False, RetryOnDisconnected=False,
                         AllowAdbRestart=False, AllowAdbHardRestart=False)
        self.save()
        profile = m9a.inspect_profile(self.exe)
        self.assertFalse(profile.start_blocker)
        self.assertIn('刷新后连接=关', profile.connection_note)
        launch, command = self.launch()
        command.assert_called_once()
        self.assertEqual(command.call_args.args[0], [str(self.exe), '--instance', 'default',
                                                   '--autostart', '--quit-after-run'])
        path = self.store / (launch.record['request_id'] + '.log')
        for text in ['已连接', '连接状态变更：已连接\n任务已全部完成！',
                     '任务链执行异常：reason=Connection failed after all retries']:
            path.write_text(text, encoding='utf-8')
            result = m9a.observe(launch, self.store)
            self.assertEqual(result['state'], 'unknown')
            self.assertIsNotNone(m9a.active_request(self.store))
            command.assert_called_once()
        self.assertIn('恢复尝试已耗尽', result['diagnostic'])

    def test_connection_failure_in_gui_never_retries_or_releases_guard(self):
        self.session.profile = m9a.inspect_profile(self.exe)
        process = Mock(pid=123, poll=Mock(return_value=0))
        with patch('games.m9a.related_processes', return_value=[]), patch(
                'games.m9a.subprocess.Popen', return_value=process) as command:
            self.assertTrue(self.session.start())
            self.wait()
            path = self.store / (self.session.record['request_id'] + '.log')
            path.write_text('Connection failed after all retries', encoding='utf-8')
            self.session.poll()
            self.wait()
            self.assertIn('恢复尝试已耗尽', self.session.message)
            self.assertEqual(self.session.record['state'], 'unknown')
            self.assertTrue(self.session.busy)
            self.assertFalse(self.session.start())
            self.assertIsNotNone(m9a.active_request(self.store))
            command.assert_called_once()

    def test_existing_gui_or_agent_prevents_forwarding(self):
        with patch('games.m9a.related_processes', return_value=[456]):
            with self.assertRaisesRegex(RuntimeError, '已有'):
                m9a.start(m9a.inspect_profile(self.exe), self.store)
        self.assertFalse(self.store.exists())

    def test_process_probe_agent_and_fail_closed(self):
        rows = [dict(Name='python.exe', ProcessId=1, ExecutablePath=str(self.exe.parent/'python/python.exe')),
                dict(Name='m9a.exe', ProcessId=2, ExecutablePath=str(self.exe)),
                dict(Name='python.exe', ProcessId=3, ExecutablePath=str(self.root/'other/python.exe'), CommandLine='python other.py')]
        response = subprocess.CompletedProcess([], 0, json.dumps(rows).encode(), b'')
        with patch('games.m9a.subprocess.run', return_value=response) as query:
            self.assertEqual(self.real_process_probe(self.exe), [1, 2])
            self.assertEqual(query.call_args.args[0][0], 'powershell.exe')
        with patch('games.m9a.subprocess.run', return_value=subprocess.CompletedProcess([], 1, b'', b'denied')):
            with self.assertRaises(RuntimeError):
                self.real_process_probe(self.exe)
        rows[-1]['ExecutablePath'] = None
        with patch('games.m9a.subprocess.run', return_value=subprocess.CompletedProcess([], 0, json.dumps(rows).encode(), b'')):
            with self.assertRaises(RuntimeError):
                self.real_process_probe(self.exe)

    def test_start_uses_cwd_and_persistent_duplicate_guard(self):
        launch, start = self.launch()
        self.assertEqual(start.call_args.kwargs['cwd'], self.exe.parent)
        self.assertEqual(start.call_args.args[0][1:], ['--instance', 'default', '--autostart', '--quit-after-run'])
        with patch('games.m9a.related_processes', return_value=[]), self.assertRaises(FileExistsError):
            m9a.start(m9a.inspect_profile(self.exe), self.store)
        other = M9ASession(store=self.store)
        self.addCleanup(other.shutdown)
        self.assertTrue(other.busy)
        self.assertEqual(other.record['request_id'], launch.record['request_id'])

    def test_exit_zero_failure_and_signal_never_imply_task_result(self):
        launch, _ = self.launch()
        for code in [None, 0, 1, -15]:
            launch.process.poll.return_value = code
            result = m9a.observe(launch, self.store)
            self.assertEqual(result['state'], 'unknown')
            self.assertEqual(result['exit_code'], code)
            self.assertIsNotNone(m9a.active_request(self.store))

    def test_spawn_failure_is_not_started(self):
        with patch('games.m9a.related_processes', return_value=[]), patch(
                'games.m9a.subprocess.Popen', side_effect=OSError('missing dependency')):
            with self.assertRaises(OSError):
                m9a.start(m9a.inspect_profile(self.exe), self.store)
        self.assertIsNone(m9a.active_request(self.store))
        self.assertEqual(m9a.read_history(self.store)[0]['state'], 'not_started')
        self.assertFalse(m9a.read_history(self.store)[0]['execution_end']['started'])

    def test_manual_release_checks_exact_request_and_absence_of_processes(self):
        launch, _ = self.launch()
        rid = launch.record['request_id']
        with self.assertRaises(ValueError):
            m9a.release_after_confirmation('0'*32, self.store)
        with patch('games.m9a.related_processes', return_value=[123]), self.assertRaises(RuntimeError):
            m9a.release_after_confirmation(rid, self.store)
        with patch('games.m9a.related_processes', side_effect=OSError('模拟查询失败')), self.assertRaises(OSError):
            m9a.release_after_confirmation(rid, self.store)
        self.assertEqual(m9a.active_request(self.store)['request_id'], rid)
        with patch('games.m9a.related_processes', return_value=[]):
            result = m9a.release_after_confirmation(rid, self.store)
        self.assertTrue(result['manually_released'])
        self.assertEqual(result['state'], 'unknown')
        self.assertIsNone(m9a.active_request(self.store))

    def test_damaged_lock_keeps_session_blocked(self):
        self.store.mkdir()
        for text in ['{broken', json.dumps(dict(request_id='a'*32))]:
            (self.store/'active.json').write_text(text, encoding='utf-8')
            other = M9ASession(store=self.store)
            self.addCleanup(other.shutdown)
            self.assertTrue(other.busy)
            self.assertIsNone(other.record)
            self.assertFalse(other.start())

    def test_save_failure_after_spawn_keeps_unknown_and_guard(self):
        write = m9a._write
        def failing(path, record):
            if record.get('pid') is not None:
                raise OSError('disk unavailable after spawn')
            write(path, record)
        with patch('games.m9a._write', side_effect=failing):
            launch, _ = self.launch()
        self.assertEqual(launch.record['state'], 'unknown')
        self.assertIn('disk unavailable', launch.record['error'])
        self.assertEqual(m9a.active_request(self.store)['request_id'], launch.record['request_id'])

    def test_mumu_ready_precedes_submission_and_persists_identity(self):
        order = []
        def ready(target, adb, **kwargs):
            self.assertEqual(target.index, '0')
            self.assertEqual(adb, self.adb)
            self.assertIsNotNone(m9a.active_request(self.store))
            order.append('ready')
            return dict(status='ready', launched=True, index='0', serial=target.serial)
        def submit(*args, **kwargs):
            order.append('submit')
            return Mock(pid=123, poll=Mock(return_value=None))
        with patch('games.mumu.ensure_ready', side_effect=ready), patch(
                'games.m9a.subprocess.Popen', side_effect=submit):
            launch = m9a.start(m9a.inspect_profile(self.exe), self.store)
        self.assertEqual(order, ['ready', 'submit'])
        self.assertEqual(m9a.active_request(self.store)['mumu_target'], launch.record['mumu_target'])
        self.assertEqual(m9a.read_history(self.store)[0]['emulator_start']['status'], 'ready')
        with patch('games.mumu.ensure_ready') as prepare, self.assertRaises(FileExistsError):
            m9a.start(m9a.inspect_profile(self.exe), self.store)
        prepare.assert_not_called()

    def test_cold_launch_uses_stable_identity_and_saves_post_boot_shutdown_snapshot(self):
        self.data['TaskItems'].append(dict(name='启动游戏', entry='StartUp', default_check=True))
        self.data['CurrentTasks'].insert(0, '启动游戏<|||>StartUp')
        self.save()
        info = dict(index='0', created_timestamp=123, is_process_started=False, is_android_started=False)
        control_calls = []
        def control(manager, args, timeout=10):
            control_calls.append(args)
            self.assertEqual(args, ['control', '-v', '0', 'launch'])
            vm = self.exe.parent/'vms/player-0/configs/vm_config.json'
            data = json.loads(vm.read_text(encoding='utf-8'))
            data['vm']['ginstance'] = 'boot-generated-id'
            vm.write_text(json.dumps(data), encoding='utf-8')
            info.update(is_process_started=True, is_android_started=True)
            return subprocess.CompletedProcess([], 0, b'', b'')
        before = self.path.read_bytes()
        with patch('games.mumu._info', side_effect=lambda *args: dict(info)), patch(
                'games.mumu._run', side_effect=control), patch('games.mumu.ensure_ready', side_effect=self.real_prepare), patch(
                'games.m9a.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'device\n', b'')), patch(
                'games.m9a.subprocess.Popen', return_value=Mock(pid=123, poll=Mock(return_value=None))) as submit:
            launch = m9a.start(m9a.inspect_profile(self.exe), self.store)
            saved = m9a.capture_mumu_target(m9a.inspect_profile(self.exe))
        self.assertEqual(len(control_calls), 1)
        submit.assert_called_once()
        self.assertEqual(launch.record['mumu_target'], saved)
        self.assertNotEqual(launch.record['mumu_start_target']['identity'], saved['identity'])
        self.assertTrue(launch.record['emulator_start']['launched'])
        self.assertEqual(m9a.active_request(self.store)['mumu_target'], saved)
        self.assertEqual(before, self.path.read_bytes())

    def test_startup_image_error_is_only_diagnostic_and_never_clears_guard(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        path = self.store/(launch.record['request_id']+'.log')
        path.write_text('连接状态变更：已连接。\n开始任务：启动游戏\n'
            'MaaControllerCachedImage image is empty\n'
            'failed to get target rect for wait_freezes [noti_ctx.name=StartUp]\n'
            '停止前状态：STOPPING\n应用已关闭', encoding='utf-8')
        with patch('games.mumu.shutdown_target') as shutdown:
            result = m9a.observe(launch, self.store)
        shutdown.assert_not_called()
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(result['session_status'], 'ended')
        self.assertIn('StartUp 取图错误', result['diagnostic'])
        self.assertEqual(m9a.active_request(self.store)['request_id'], launch.record['request_id'])

    def test_preparation_failure_never_submits_or_closes_and_restores_gui(self):
        self.session.profile = m9a.inspect_profile(self.exe)
        with patch('games.mumu.ensure_ready', side_effect=TimeoutError('ADB 未就绪')), patch(
                'games.m9a.subprocess.Popen') as submit, patch('games.mumu.shutdown_target') as close:
            self.assertTrue(self.session.start())
            self.wait()
        submit.assert_not_called()
        close.assert_not_called()
        self.assertFalse(self.session.busy)
        self.assertIsNone(m9a.active_request(self.store))
        record = m9a.read_history(self.store)[0]
        self.assertEqual(record['state'], 'not_started')
        self.assertEqual(record['emulator_start']['status'], 'failed')
        self.assertIn('ADB 未就绪', record['process'])
        self.assertEqual(record['emulator_shutdown']['status'], 'blocked')

    def test_wrong_instance_and_new_occupant_or_config_change_block_submission(self):
        with patch('games.m9a.capture_mumu_target', return_value=dict(manager=str(self.adb.parent/'MuMuManager.exe'),
                serial='127.0.0.1:54321', index='2', identity='fixture')), patch(
                'games.mumu.ensure_ready') as prepare, patch('games.m9a.subprocess.Popen') as submit:
            with self.assertRaisesRegex(ValueError, '实例 0'):
                m9a.start(m9a.inspect_profile(self.exe), self.store)
        prepare.assert_not_called()
        submit.assert_not_called()
        with patch('games.m9a.related_processes', side_effect=[[], [999]]), patch('games.m9a.subprocess.Popen') as submit:
            with self.assertRaisesRegex(RuntimeError, '占用'):
                m9a.start(m9a.inspect_profile(self.exe), self.store)
        submit.assert_not_called()
        def change(*args, **kwargs):
            self.data['TaskItems'][1]['option'][0]['data']['count'] = '9'
            self.save()
            return dict(status='ready')
        with patch('games.mumu.ensure_ready', side_effect=change), patch('games.m9a.subprocess.Popen') as submit:
            with self.assertRaisesRegex(ValueError, '配置已变化'):
                m9a.start(m9a.inspect_profile(self.exe), self.store)
        submit.assert_not_called()

    def test_preparation_progress_does_not_block_ui_or_allow_duplicate(self):
        self.session.profile = m9a.inspect_profile(self.exe)
        observed = []
        timer = QTimer()
        timer.setInterval(5)
        timer.timeout.connect(lambda: observed.append(self.session.message))
        timer.start()
        def prepare(*args, progress, **kwargs):
            progress('正在启动 MuMu 实例 0')
            time.sleep(.06)
            progress('等待 MuMu Android 及指定 ADB 设备就绪')
            time.sleep(.06)
            return dict(status='ready')
        with patch('games.mumu.ensure_ready', side_effect=prepare), patch(
                'games.m9a.subprocess.Popen', return_value=Mock(pid=123, poll=Mock(return_value=None))) as submit:
            self.assertTrue(self.session.start())
            self.assertFalse(self.session.start())
            self.wait()
        timer.stop()
        self.assertIn('正在启动 MuMu 实例 0', observed)
        self.assertIn('等待 MuMu Android 及指定 ADB 设备就绪', observed)
        submit.assert_called_once()

    def test_startup_task_warning_uses_saved_selection_without_writes(self):
        before = self.path.read_bytes()
        self.assertIn('未勾选“启动游戏”', m9a.inspect_profile(self.exe).connection_note)
        self.assertEqual(before, self.path.read_bytes())
        self.data['TaskItems'].append(dict(name='启动游戏', entry='StartUp', default_check=True))
        self.data['CurrentTasks'].insert(0, '启动游戏<|||>StartUp')
        self.save()
        profile = m9a.inspect_profile(self.exe)
        self.assertNotIn('未勾选“启动游戏”', profile.connection_note)
        self.assertEqual(profile.tasks[0], '启动游戏')

    def test_settings_are_separate_from_upstream_tasks(self):
        path = self.root/'m9a_settings.json'
        before = self.path.read_bytes()
        save_m9a_settings(str(self.exe), 'default', path)
        self.assertEqual(load_m9a_settings(path), dict(executable=str(self.exe), instance='default', close_mumu=True, quit_m9a=True))
        self.assertEqual(self.path.read_bytes(), before)

    def test_quit_preference_defaults_persistence_and_unsafe_combination(self):
        path = self.root/'preferences.json'
        self.assertTrue(load_m9a_settings(path)['quit_m9a'])
        save_m9a_settings(str(self.exe), 'default', path, close_mumu=False, quit_m9a=False)
        self.assertTrue(load_m9a_settings(path)['quit_m9a'])
        self.assertTrue(load_m9a_settings(path)['close_mumu'])
        profile = m9a.inspect_profile(self.exe)
        self.assertNotIn('--quit-after-run', m9a.build_start_command(profile, quit_m9a=False))
        with self.assertRaisesRegex(ValueError, '保留 M9A'):
            m9a.start(profile, self.store, quit_m9a=False)
        self.assertFalse(self.store.exists())
        self.session.profile = profile
        self.assertFalse(self.session.start(quit_m9a=False, close_mumu=True))

    def test_keep_window_keeps_guard_and_never_closes_mumu(self):
        with patch('games.m9a.subprocess.Popen', return_value=Mock(pid=123, poll=Mock(return_value=None))) as submit:
            launch = m9a.start(m9a.inspect_profile(self.exe), self.store, quit_m9a=False, close_mumu=False)
        self.assertNotIn('--quit-after-run', submit.call_args.args[0])
        with patch('games.mumu.shutdown_target') as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        close.assert_not_called()
        self.assertFalse(result['quit_m9a'])
        self.assertIsNotNone(m9a.active_request(self.store))

    def test_gui_uses_saved_identity_and_default_cleanup_without_rewriting_file(self):
        settings = self.root/'settings.json'
        m9a_settings = settings.with_name('m9a_settings.json')
        save_m9a_settings(str(self.exe), 'default', m9a_settings, quit_m9a=False, close_mumu=False)
        original = m9a_settings.read_bytes()
        window = MainWindow(settings_path=settings, m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.addCleanup(window.deleteLater)
        with patch.object(self.session, 'start', return_value=True) as start:
            window.start_m9a()
            self.wait()
            start.assert_called_once_with(close_mumu=True, quit_m9a=True)
        self.assertEqual(window.saved['1999']['executable'], str(self.exe))
        self.assertEqual(window.saved['1999']['instance'], 'default')
        self.assertEqual(m9a_settings.read_bytes(), original)
        self.assertFalse(hasattr(window, 'm9a_save'))

    def test_gui_1999_plan_picker_applies_and_rename_preserves_snapshot(self):
        from games import task_switches

        window = MainWindow(settings_path=self.root/'settings.json', m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.addCleanup(window.upstream_pool.shutdown)
        self.addCleanup(window.deleteLater)
        book = window.switch_plans['1999']
        switches = {'combat': True}
        book.edit('new', name='普通', source=lambda: Mock(switches=switches))
        window.reload_switch_panel('1999')
        picker, _, actions = window.switch_widgets['1999']
        self.assertEqual(list(actions), ['view', 'new', 'rename', 'overwrite', 'delete'])
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QHelpEvent, QWheelEvent

        wheel = QWheelEvent(QPointF(), QPointF(), QPoint(), QPoint(0, -120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        APP.sendEvent(picker, wheel)
        self.assertEqual(picker.currentIndex(), 0)
        window.show()
        for game in ('1999', 'zzz'):
            window.stack.setCurrentWidget(window.pages[game])
            for item in window.switch_widgets[game][2].values():
                boxes = []
                for x in (0, 10):
                    pos = QPoint(x, 0)
                    APP.sendEvent(item, QHelpEvent(QEvent.Type.ToolTip, pos, item.mapToGlobal(pos)))
                    self.assertTrue(item.tip.isVisible())
                    self.assertEqual(item.tip.text(), item.toolTip())
                    boxes.append(item.tip.geometry())
                self.assertEqual(boxes[0], boxes[1])
                self.assertLessEqual(abs(boxes[0].center().x() - item.mapToGlobal(item.rect().center()).x()), 1)
                self.assertEqual(item.mapToGlobal(QPoint()).y() - (boxes[0].bottom() + 1), 6)
                APP.sendEvent(item, QEvent(QEvent.Type.Leave))
                self.assertFalse(item.tip.isVisible())
        window.stack.setCurrentWidget(window.pages['1999'])
        key = picker.itemData(1)
        original = self.path.read_bytes()
        change = task_switches.Change(self.path, original, original, switches)

        def wait_for_edit():
            deadline = time.monotonic() + 3
            while window.switch_pending and time.monotonic() < deadline:
                APP.processEvents()
                time.sleep(.005)
            self.assertFalse(window.switch_pending)

        with patch.object(self.session, 'switch_guard'), patch.object(task_switches, 'm9a_change', return_value=change):
            picker.setCurrentIndex(1)
            picker.activated.emit(1)
            wait_for_edit()
            self.assertEqual(book.read()['selected'], key)
        with patch.object(window, 'plan_name', return_value='日常'), patch.object(
                task_switches, 'm9a_change') as upstream:
            actions['rename'].click()
            wait_for_edit()
            upstream.assert_not_called()
        self.assertEqual(book.read()['selected'], key)
        self.assertEqual(book.selected(), {'name': '日常', 'switches': switches})
        self.assertEqual(picker.currentText(), '日常')
        self.assertEqual(self.path.read_bytes(), original)

        book.edit('use_upstream')
        window.reload_switch_panel('1999')
        with patch.object(self.session, 'switch_guard'), patch.object(
                task_switches, 'm9a_change', side_effect=ValueError('当前列表新增：魔精诈唬牌')), patch.object(
                window, 'detail_message', return_value=True):
            picker.setCurrentIndex(1)
            picker.activated.emit(1)
            wait_for_edit()
        self.assertIsNone(book.selected())
        self.assertEqual(picker.currentData(), key)
        self.assertIn('未应用', window.switch_widgets['1999'][1].text())
        root = self.root.resolve()
        declaration = root / 'src/zzz_od/application/daily_signin'
        declaration.mkdir(parents=True)
        (declaration / 'daily_signin_factory.py').write_text('raise AssertionError("禁止执行上游模块")', encoding='utf-8')
        (declaration / 'daily_signin_const.py').write_text(
            "APP_ID = 'daily_signin'\nAPP_NAME = '每日签到'\n", encoding='utf-8')
        window.saved['zzz']['root'] = str(root)
        for game, values in (('1999', switches), ('zzz', {'unused_app': False, 'daily_signin': True})):
            snapshot = window.switch_plans[game]
            if game == 'zzz':
                snapshot.edit('new', name='另一份方案', source=lambda: Mock(switches=values))
                window.reload_switch_panel(game)
                window.update_controls()
            saved = snapshot.path.read_bytes()
            with patch.object(task_switches, 'm9a_change', return_value=change) as read, patch.object(
                    snapshot, 'apply') as apply:
                window.switch_widgets[game][2]['view'].click()
                dialog = window.findChild(QDialog, 'PlanView')
                text = dialog.findChild(QTextEdit)
                self.assertTrue(text.isReadOnly())
                lines = text.toPlainText().splitlines()
                if game == '1999':
                    self.assertEqual(len(read.call_args.args), 2)
                    self.assertEqual(lines, ['已开启任务', 'combat', '已关闭任务', '无'])
                else:
                    read.assert_not_called()
                    self.assertEqual(lines, ['已开启任务', '每日签到', '已关闭任务', '任务名称待确认（1）'])
                    self.assertIn('unused_app', text.toolTip())
                apply.assert_not_called()
                dialog.close()
                APP.processEvents()
            self.assertEqual(snapshot.path.read_bytes(), saved)
        replacement = {**switches, '魔精诈唬牌<|||>CritterBluff': False}
        with patch.object(self.session, 'switch_guard'), patch.object(
                task_switches, 'm9a_change', return_value=Mock(switches=replacement)), patch.object(
                window, 'detail_message', return_value=True):
            actions['overwrite'].click()
            wait_for_edit()
        self.assertEqual(book.read()['plans'][key]['switches'], replacement)
        self.assertIsNone(book.selected())
        self.assertEqual(picker.currentIndex(), 0)

    def test_auto_close_background_and_history_release_without_game_success(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        self.session.launch, self.session.record, self.session.busy = launch, launch.record, True
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        def close(target, *, before_shutdown):
            self.assertEqual(target.index, '0')
            before_shutdown()
            self.assertIsNotNone(m9a.active_request(self.store))
            time.sleep(.1)
            return dict(status='stopped', reason='官方 info 已核实停止')
        with patch('games.mumu.shutdown_target', side_effect=close) as shutdown:
            self.session.poll()
            self.assertFalse(self.session.start())
            self.wait()
            m9a.observe(launch, self.store, auto_cleanup=True)
        timer.stop()
        self.assertGreater(len(ticks), 2)
        shutdown.assert_called_once()
        self.assertFalse(self.session.busy)
        self.assertIsNone(self.session.launch)
        self.assertIsNone(m9a.active_request(self.store))
        result = m9a.read_history(self.store)[0]
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(result['upstream_outcome'], 'succeeded')
        self.assertTrue(result['execution_end']['started'])
        self.assertEqual(result['session_status'], 'ended')
        self.assertEqual(result['emulator_shutdown']['status'], 'stopped')
        self.assertTrue(result['protection_released'])
        self.assertEqual(len(m9a.read_history(self.store)), 1)
        with patch('games.m9a.related_processes', side_effect=AssertionError('不能重判已完成的旧会话')):
            self.assertTrue(m9a.observe(launch, self.store, auto_cleanup=True)['protection_released'])

    def test_already_stopped_after_session_does_not_send_shutdown(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        info = dict(index='0', created_timestamp=123, is_process_started=False, is_android_started=False)
        with patch('games.mumu._info', return_value=info), patch(
                'games.mumu._run', side_effect=AssertionError('已停止不得发关闭命令')):
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        self.assertEqual(result['emulator_shutdown']['status'], 'already_stopped')
        self.assertIsNone(m9a.active_request(self.store))

    def test_normal_session_with_close_disabled_releases_without_control(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)), close_mumu=False)
        self.session_trace(launch)
        with patch('games.mumu.shutdown_target') as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        close.assert_not_called()
        self.assertEqual(result['emulator_shutdown']['status'], 'disabled')
        self.assertTrue(result['protection_released'])
        self.assertIsNone(m9a.active_request(self.store))

    def test_current_trace_success_releases_only_after_mumu_verification(self):
        launch = self.launch_with_target()
        self.session_trace(launch)
        self.session.launch, self.session.record, self.session.busy = launch, launch.record, True
        window = MainWindow(settings_path=self.root/'settings.json', m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.addCleanup(window.deleteLater)
        window.show_detail('1999')

        def close(target, *, before_shutdown):
            self.assertEqual(target.index, '0')
            before_shutdown()
            self.assertIsNotNone(m9a.active_request(self.store))
            return dict(status='stopped', reason='核实已停止')

        with patch('games.mumu.shutdown_target', side_effect=close) as shutdown:
            self.session.poll()
            self.wait()
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        shutdown.assert_called_once()
        self.assertIn('上游队列成功', window.log.toPlainText())
        self.assertIn('已关闭', window.log.toPlainText())
        self.assertEqual(result['upstream_outcome'], 'succeeded')
        self.assertEqual(result['state'], 'unknown')
        self.assertTrue(result['protection_released'])
        self.assertIsNone(m9a.active_request(self.store))

    def test_current_trace_terminal_results_and_incomplete_job(self):
        launch = self.launch_with_target()
        good = self.session_trace(launch)
        lines = good.splitlines()
        prefix = lines[0].split(' 程序版本：', 1)[0]
        stop = next(line for line in lines if '停止前状态：' in line)
        close = lines[-1]
        first_job = next(i for i, line in enumerate(lines) if '队列任务开始' in line)
        last_return = max(i for i, line in enumerate(lines) if '队列任务完成' in line)
        refused = (prefix.replace('[INF]', '[WRN]') + '[inst=配置 1/default][src=UI][op=StartTask] '
                   '操作被拒绝：启动任务被拒绝：未选择连接目标 | controller=Adb')
        with patch('games.mumu.shutdown_target') as shutdown:
            for text, outcome in (
                    (good.replace('SUCCEEDED', 'FAILED'), 'failed'),
                    ('\n'.join([*lines[:first_job+1], stop.replace('SUCCEEDED', 'STOPPED'), close, '']), 'stopped'),
                    ('\n'.join([*lines[:first_job+1], stop.replace('SUCCEEDED', 'NOT_STARTED'), close, '']), 'unknown'),
                    ('\n'.join([*lines[:2], refused, close, '']), 'rejected'),
                    ('\n'.join([*lines[:last_return], *lines[last_return+1:], '']), 'unknown'),
                    (good + 'Unhandled exception. test\n', 'interrupted')):
                with self.subTest(outcome=outcome):
                    path = self.store/(launch.record['request_id']+'.log')
                    path.write_text(text, encoding='utf-8')
                    result = m9a.observe(launch, self.store, auto_cleanup=True)
                    self.assertEqual(result['upstream_outcome'], outcome)
                    self.assertEqual(result['emulator_shutdown']['status'], 'blocked')
                    self.assertIsNotNone(m9a.active_request(self.store))
            shutdown.assert_not_called()

    def test_async_stop_allows_only_the_outstanding_job_to_return(self):
        launch = self.launch_with_target()
        lines = self.session_trace(launch).splitlines()
        job = next(i for i, line in enumerate(lines) if '队列任务开始' in line)
        stop = lines[-2].split('停止前状态：')[0]
        for previous in ('NOT_STARTED', 'STOPPING'):
            events = [*lines[:job+1], stop + '停止前状态：' + previous, lines[job+1]]
            for tail, outcome, reason in (
                ([], 'unknown', '最终结果未确认'),
                ([stop + '停止前状态：STOPPING'], 'unknown', '最终结果未确认'),
                ([stop.replace('/default]', '/other]') + '停止前状态：STOPPED'], 'unknown', '其他实例'),
                ([lines[job+1]], 'unknown', '返回事件顺序冲突'),
                ([lines[job]], 'unknown', '开始事件顺序冲突'),
                ([stop + '停止前状态：SUCCEEDED'], 'unknown', '最终结果未确认'),
                ([stop + '停止前状态：STOPPED'], 'stopped', '上游队列已停止'),
            ):
                with self.subTest(previous=previous, tail=tail):
                    trace = m9a._session_trace(launch.record, self.store,
                        output='\n'.join([*events, *tail, lines[-1], '']))
                    self.assertEqual(trace['outcome'], outcome)
                    self.assertIn(reason, trace['reason'])

    def test_known_failure_survives_stop_without_confirming_session_end(self):
        launch = self.launch_with_target()
        lines = self.session_trace(launch).splitlines()
        stop = lines[-2].split('停止前状态：')[0]
        monitor = stop.replace('[src=Worker][op=StopTask]', '[src=Monitor][op=MonitorLog]')
        failure = monitor + '任务失败：collect：模拟原因'
        foreign = stop.replace('/default]', '/other]') + '停止前状态：STOPPED'
        for previous in ('NOT_STARTED', 'STOPPING'):
            for tail in ([], [foreign]):
                with self.subTest(previous=previous, tail=tail):
                    events = [*lines[:-3], failure, stop + '停止前状态：' + previous, *tail, lines[-1], '']
                    output = '\n'.join(events)
                    trace = m9a._session_trace(launch.record, self.store, output=output)
                    self.assertEqual(trace['outcome'], 'unknown')
                    self.assertIsNone(trace['normal'])
                    self.assertTrue(trace['reason'].startswith('collect失败，最终状态待复核'))
                    self.assertIn('collect：模拟原因', trace['reason'])
                    self.assertIn('停止流程', trace['reason'])
                    if tail:
                        self.assertIn('其他实例', trace['reason'])

        other = m9a._session_trace(launch.record, self.store,
            output=output.replace(failure, failure.replace('/default]', '/other]')))
        self.assertEqual(other['outcome'], 'unknown')
        self.assertNotIn('collect', other['reason'])
        path = self.store / (launch.record['request_id'] + '.log')
        path.write_text(output, encoding='utf-8')
        with patch('games.m9a.related_processes', return_value=[456]), patch('games.mumu.shutdown_target') as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
            self.assertEqual(result['session_status'], 'waiting_agents')
            self.assertEqual(result['upstream_outcome'], 'unknown')
            self.assertIn('collect失败', result['session_evidence']['reason'])
            self.assertIsNotNone(m9a.active_request(self.store))
            close.assert_not_called()

    def test_current_trace_rejects_unmatched_scope_pid_and_mixed_headers(self):
        launch = self.launch_with_target()
        good = self.session_trace(launch)
        lines = good.splitlines()
        path = self.store/(launch.record['request_id']+'.log')
        foreign_pid = lines[0].split('][INF]', 1)[0] + '][ERR][Px9876][Tx9] foreign output\n'
        with patch('games.mumu.shutdown_target') as close:
            for text in (good.replace('入口=[Combat]', '入口=[Other]'), good.replace('[instance, default]', '[instance, other]'),
                         good + foreign_pid, good + '\n'.join(lines[:2]) + '\n'):
                path.write_text(text, encoding='utf-8')
                self.assertEqual(m9a.observe(launch, self.store, auto_cleanup=True)['upstream_outcome'], 'unknown')
            path.write_text(good, encoding='utf-8')
            launch.process.pid = 999
            self.assertEqual(m9a.observe(launch, self.store, auto_cleanup=True)['upstream_outcome'], 'unknown')
            close.assert_not_called()

    def test_scope_checks_identity_and_multiplicity_independent_of_order(self):
        launch = self.launch_with_target()
        good = self.session_trace(launch)
        record = dict(launch.record)
        items = list(reversed(record['selected_task_items']))
        self.assertGreater(len({item['entry'] for item in items}), 1)
        for scope, outcome in ((items, 'succeeded'), (items[:-1], 'unknown'),
                               (items + items[:1], 'unknown'), ([items[-1], *items[1:]], 'unknown')):
            with self.subTest(scope=scope):
                record.update(selected_task_items=scope, tasks=[item['name'] for item in scope])
                trace = m9a._session_trace(record, self.store, output=good)
                self.assertEqual(trace['outcome'], outcome)

    def test_current_trace_live_guards_and_read_only_history(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        path = self.store/(launch.record['request_id']+'.json')
        active = self.store/'active.json'
        for probe in ([456], RuntimeError('进程清单不可读')):
            options = {'side_effect': probe} if isinstance(probe, Exception) else {'return_value': probe}
            with patch('games.m9a.related_processes', **options), patch('games.mumu.shutdown_target') as close:
                result = m9a.observe(launch, self.store, auto_cleanup=True)
                self.assertEqual(result['upstream_outcome'], 'succeeded')
                self.assertIsNotNone(m9a.active_request(self.store))
                close.assert_not_called()
        with patch('games.m9a.related_processes', side_effect=[[], [], [456]]), patch('games.mumu._run') as shutdown:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
            self.assertEqual(result['session_status'], 'waiting_agents')
            shutdown.assert_not_called()
        # 模拟旧记录没有新字段，读取只重算显示证据。
        old = json.loads(path.read_bytes())
        old.pop('upstream_outcome')
        m9a._write(path, old)
        before = (path.read_bytes(), active.read_bytes())
        with patch('games.m9a.related_processes') as probe, patch('games.mumu.shutdown_target') as close:
            self.assertEqual(m9a.read_history(self.store)[0]['upstream_outcome'], 'succeeded')
            probe.assert_not_called()
            close.assert_not_called()
        self.assertEqual((path.read_bytes(), active.read_bytes()), before)

    def test_current_trace_config_mismatch_and_disabled_shutdown_keep_mumu(self):
        launch = self.launch_with_target()
        self.session_trace(launch)
        active = m9a.active_request(self.store)
        active['config_fingerprint'] = 'different configuration'
        m9a._write(self.store/'active.json', active)
        with patch('games.mumu.shutdown_target') as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
            self.assertEqual(result['emulator_shutdown']['status'], 'blocked')
            self.assertIn('配置', result['emulator_shutdown']['reason'])
            self.assertIsNotNone(m9a.active_request(self.store))
            self.store = self.root/'keep-mumu'
            launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)), close_mumu=False)
            self.session_trace(launch)
            result = m9a.observe(launch, self.store, auto_cleanup=True)
            self.assertEqual(result['upstream_outcome'], 'succeeded')
            self.assertEqual(result['emulator_shutdown']['status'], 'disabled')
            self.assertIsNone(m9a.active_request(self.store))
            close.assert_not_called()

    def test_other_instance_device_restore_is_not_execution_but_foreign_work_is_blocked(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        text = self.session_trace(launch)
        lines = text.splitlines(keepends=True)
        prefix = lines[0].split('[cfg=Default]')[0]
        # 筛选自11月8日首个启动器请求cf99e547的第60行，替换时间以关联测试请求。
        restore = prefix + ('[cfg=Default][inst=日常-活动/78b0553e][src=UI][op=ChangeDevice] '
            '当前连接目标变更：controller=Adb, device=MuMu（127.0.0.1:16384)\n')
        path = self.store/(launch.record['request_id']+'.log')
        for foreign in [restore.replace('[src=UI][op=ChangeDevice]', '[src=UI][op=StartTask]'),
                        restore.replace('[src=UI][op=ChangeDevice]', '[src=Worker][op=ExecuteTaskQueue]'),
                        restore.replace('[src=UI][op=ChangeDevice]', '[src=Worker][op=StopTask]')]:
            path.write_text(''.join(lines[:2])+foreign+''.join(lines[2:]), encoding='utf-8')
            with patch('games.mumu.shutdown_target') as close:
                result = m9a.observe(launch, self.store, auto_cleanup=True)
            close.assert_not_called()
            self.assertIn('其他实例', result['session_evidence']['reason'])
        path.write_text(''.join(lines[:2])+restore+''.join(lines[2:]), encoding='utf-8')
        self.assertNotIn('关闭游戏', text)  # 任务范围也没有Close1999，不作为收尾前提。
        with patch('games.mumu.shutdown_target', return_value=dict(status='stopped', reason='核实已停止')) as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        close.assert_called_once()
        self.assertEqual(close.call_args.args[0].index, '0')
        self.assertTrue(result['protection_released'])
        self.assertEqual(result['state'], 'unknown')

    def test_run_preference_is_fixed_before_background_submission(self):
        self.session.profile = m9a.inspect_profile(self.exe)
        with patch('games.m9a.subprocess.Popen', return_value=Mock(pid=123, poll=Mock(return_value=None))):
            self.assertTrue(self.session.start(close_mumu=False))
            self.assertFalse(self.session.start(close_mumu=True))
            self.wait()
        self.assertFalse(self.session.record['close_mumu_on_finish'])
        self.assertFalse(self.session.record['emulator_shutdown']['enabled'])

    def test_trace_alone_cannot_close_with_live_agent_or_unknown_process(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        for probe in [[999], RuntimeError('不可读')]:
            with self.subTest(probe=probe), patch('games.m9a.related_processes',
                    **({'side_effect': probe} if isinstance(probe, Exception) else {'return_value': probe})), patch(
                    'games.mumu.shutdown_target') as close:
                result = m9a.observe(launch, self.store, auto_cleanup=True)
            close.assert_not_called()
            self.assertFalse(result.get('protection_released', False))
            self.assertIsNone(result['execution_end']['target_released'])
        launch.process.poll.side_effect = OSError('句柄不可用')
        with patch('games.mumu.shutdown_target') as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        close.assert_not_called()
        self.assertEqual(result['session_status'], 'unknown')
        self.assertIn('状态无法确认', result['process'])
        self.assertIsNotNone(m9a.active_request(self.store))

    def test_rejection_stop_failure_incomplete_and_abnormal_exit_block(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        text = self.session_trace(launch)
        path = self.store/(launch.record['request_id']+'.log')
        cases = [text + '启动任务被拒绝：未选择连接目标\n', text + 'Unhandled exception\n',
                 text.replace('停止前状态：SUCCEEDED', '停止前状态：STOPPED'),
                 text.replace('停止前状态：SUCCEEDED', '停止前状态：FAILED'),
                 text.replace('停止前状态：SUCCEEDED', '停止前状态：NOT_STARTED'),
                 text.replace('/default]', '/other]'),
                 text.replace('>>> 任务 队列任务开始（异步）。', '任务已全部完成！'),
                 text.replace('>>> 任务 队列任务完成（异步）。', '队列仍在执行'),
                 text.replace('应用已关闭', '未知结束'), text.rstrip()]
        with patch('games.mumu.shutdown_target') as close:
            for value in cases:
                with self.subTest(value=value[-70:]):
                    path.write_text(value, encoding='utf-8')
                    result = m9a.observe(launch, self.store, auto_cleanup=True)
                    self.assertEqual(result['state'], 'unknown')
                    self.assertNotEqual(result['session_evidence']['normal'], True)
                    self.assertIsNotNone(m9a.active_request(self.store))
            path.write_text(text, encoding='utf-8')
            for code in [1, -15]:
                launch.process.poll.return_value = code
                result = m9a.observe(launch, self.store, auto_cleanup=True)
                self.assertFalse(result.get('protection_released', False))
            close.assert_not_called()

    def test_auto_close_identity_change_never_sends_shutdown_or_retries(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        vm = self.exe.parent/'vms/player-0/configs/vm_config.json'
        data = json.loads(vm.read_text(encoding='utf-8'))
        data['vm']['ginstance'] = 'another-boot'
        vm.write_text(json.dumps(data), encoding='utf-8')
        with patch('games.mumu.shutdown_target', wraps=m9a.mumu.shutdown_target) as close:
            result = m9a.observe(launch, self.store, auto_cleanup=True)
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        close.assert_called_once()
        self.assertEqual(result['emulator_shutdown']['status'], 'unknown')
        self.assertIn('身份', result['emulator_shutdown']['reason'])
        self.assertIsNotNone(m9a.active_request(self.store))

    def test_close_failure_or_timeout_keeps_guard_and_manual_fallback(self):
        for status in ['failed', 'unknown']:
            with self.subTest(status=status):
                self.store = self.root/status
                launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
                self.session_trace(launch)
                with patch('games.mumu.shutdown_target', return_value=dict(status=status, reason='失败或验证超时')) as close:
                    m9a.observe(launch, self.store, auto_cleanup=True)
                    result = m9a.observe(launch, self.store, auto_cleanup=True)
                close.assert_called_once()
                self.assertIsNotNone(m9a.active_request(self.store))
                self.assertEqual(result['emulator_shutdown']['status'], status)
                with patch('games.mumu.shutdown_target', return_value=dict(status='already_stopped', reason='人工核实已停止')):
                    result = m9a.close_after_confirmation(launch.record['request_id'], self.store)
                self.assertTrue(result['manual_end_confirmed'])
                self.assertEqual(result['state'], 'unknown')

    def test_new_occupant_at_last_check_blocks_close_and_release(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        with patch('games.m9a.related_processes', side_effect=[[], [], [999]]), patch(
                'games.mumu.shutdown_target', wraps=m9a.mumu.shutdown_target):
            result = m9a.observe(launch, self.store, auto_cleanup=True)
        self.assertEqual(result['session_status'], 'waiting_agents')
        self.assertIsNone(result['execution_end']['ended'])
        self.assertIsNone(result['execution_end']['target_released'])
        self.assertEqual(result['emulator_shutdown']['status'], 'unknown')
        self.assertIsNotNone(m9a.active_request(self.store))

    def test_changed_request_protection_cannot_be_released_or_closed(self):
        launch, _ = self.launch(Mock(pid=123, poll=Mock(return_value=0)))
        self.session_trace(launch)
        other = m9a.active_request(self.store)
        other['request_id'] = '0'*32
        m9a._write(self.store/'active.json', other)
        with patch('games.mumu.shutdown_target') as close:
            m9a.observe(launch, self.store, auto_cleanup=True)
        close.assert_not_called()
        self.assertEqual(m9a.active_request(self.store)['request_id'], '0'*32)

    def test_shutdown_preference_and_history_never_infer_natural_completion(self):
        path = self.root/'local_settings.json'
        save_m9a_settings(str(self.exe), 'default', path, close_mumu=False)
        self.assertTrue(load_m9a_settings(path)['close_mumu'])
        path.write_text(json.dumps(dict(executable=str(self.exe), instance='default')), encoding='utf-8')
        self.assertTrue(load_m9a_settings(path)['close_mumu'])
        launch, _ = self.launch()
        (self.store/(launch.record['request_id'] + '.log')).write_text('任务已全部完成！', encoding='utf-8')
        with patch('games.mumu.shutdown_target') as shutdown:
            for code in [None, 0, 1, -15]:
                launch.process.poll.return_value = code
                result = m9a.observe(launch, self.store)
                self.assertEqual(result['state'], 'unknown')
                self.assertEqual(result['emulator_shutdown']['status'], 'waiting' if code is None else 'blocked')
                self.assertIsNotNone(m9a.active_request(self.store))
            shutdown.assert_not_called()
        self.assertEqual(m9a.read_history(self.store)[0]['emulator_shutdown']['status'], 'blocked')

    def test_entry_output_supports_utf8_and_windows_ansi_without_changing_result(self):
        launch, _ = self.launch()
        path = self.store / (launch.record['request_id'] + '.log')
        message = '启动任务被拒绝：未选择连接目标'
        for encoding in ['utf-8', 'cp936']:
            path.write_bytes(message.encode(encoding))
            with patch('games.m9a.locale.getencoding', return_value='cp936'):
                observed = m9a.observe(launch, self.store)
            self.assertEqual(observed['entry_output'], message)
            self.assertEqual(observed['state'], 'unknown')
            self.assertIn('未选择连接目标', observed['diagnostic'])
            self.assertIsNotNone(m9a.active_request(self.store))
        path.write_bytes(((message + '\n') * 3000).encode('utf-8'))
        with patch('games.m9a.locale.getencoding', return_value='cp936'):
            output = m9a.read_entry_output(self.store, launch.record['request_id'])
        self.assertTrue(output.startswith(message))
        self.assertNotIn('\ufffd', output)

    def test_notification_text_and_internal_run_id_cannot_authorize_shutdown(self):
        launch, _ = self.launch()
        launch.process.poll.return_value = 0
        path = self.store/(launch.record['request_id'] + '.log')
        messages = [
            '{"message":"任务已全部完成！"}',
            '{"instance":"default","runId":1,"status":"SUCCEEDED"}',
            '准备执行任务队列：任务数量=6\n停止前状态：SUCCEEDED\n应用已关闭',
            '启动任务被拒绝：未选择连接目标',
            '任务已放弃\n停止前状态：STOPPED',
            '任务失败\n停止前状态：FAILED',
            'Unhandled exception',
        ]
        with patch('games.mumu.shutdown_target') as shutdown:
            for message in messages:
                with self.subTest(message=message):
                    path.write_text(message, encoding='utf-8')
                    result = m9a.observe(launch, self.store)
                    self.assertEqual(result['state'], 'unknown')
                    self.assertIsNone(result['execution_end']['started'])
                    self.assertTrue(result['execution_end']['ended'])
                    self.assertTrue(result['execution_end']['target_released'])
                    self.assertEqual(result['emulator_shutdown']['status'], 'blocked')
                    self.assertIsNotNone(m9a.active_request(self.store))
            shutdown.assert_not_called()
        history = m9a.read_history(self.store)[0]
        self.assertEqual(history['execution_end'], result['execution_end'])

    def test_entry_exit_with_live_agent_keeps_session_and_request_blocked(self):
        launch, _ = self.launch()
        launch.process.poll.return_value = 0
        self.session.launch = launch
        self.session.record = launch.record
        self.session.busy = True
        with patch('games.mumu.shutdown_target') as shutdown, patch(
                'games.m9a.related_processes', return_value=[999]):
            self.session.poll()
            self.wait()
            self.assertTrue(self.session.busy)
            self.assertFalse(self.session.start())
            self.session.release()
            self.wait()
            self.assertTrue(self.session.busy)
            self.assertIsNotNone(m9a.active_request(self.store))
            shutdown.assert_not_called()

    def test_qt_query_remains_responsive_and_inspect_never_starts(self):
        ticks = []
        profile = m9a.inspect_profile(self.exe)
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        def result(*args):
            time.sleep(.12)
            return profile
        with patch('ui.m9a_session.m9a.inspect_profile', side_effect=result):
            self.session.query(self.exe, 'default')
            self.wait()
        timer.stop()
        self.assertGreater(len(ticks), 2)
        self.session.allow_execution = False
        self.assertFalse(self.session.start())

    def test_owned_exit_requires_readable_empty_inventory_for_session_end(self):
        launch, _ = self.launch()
        self.assertEqual(m9a.observe(launch, self.store)['session_status'], 'entry_running')
        launch.process.poll.return_value = 0
        for probe, expected in [([99], 'waiting_agents'), (RuntimeError('unreadable'), 'unknown'), ([], 'ended')]:
            with self.subTest(probe=probe), patch('games.m9a.related_processes',
                    **({'side_effect': probe} if isinstance(probe, Exception) else {'return_value': probe})):
                observed = m9a.observe(launch, self.store)
            self.assertEqual(observed['session_status'], expected)
            self.assertEqual(observed['state'], 'unknown')
            self.assertIsNone(observed['execution_end']['started'])
            self.assertEqual(observed['execution_end']['ended'], True if expected == 'ended' else None)
            self.assertIsNotNone(m9a.active_request(self.store))

    def test_restart_without_arguments_does_not_resume_the_original_daily(self):
        launch = self.launch_with_target()
        normal = self.session_trace(launch)
        header = normal.split('[src=Worker]', 1)[0]
        restart = '检测到更新包中的主程序入口：m9a.exe\r\n当前 MFA 进程即将退出。\r\n'
        empty = '启动参数：数量=0，内容=[]\r\n'
        trace = m9a._session_trace(launch.record, self.store, output=header + restart + empty)
        self.assertIs(trace['started'], False)
        self.assertTrue(trace['update_handoff'])
        # A second autostart header alone cannot associate a replacement process.
        unowned = m9a._session_trace(launch.record, self.store, output=header + restart + normal)
        self.assertIsNone(unowned['started'])
        self.assertEqual(unowned['outcome'], 'update_handoff')

    def test_update_handoff_waits_for_occupants_and_never_inherits_their_result(self):
        launch = self.launch_with_target()
        log = self.session_trace(launch)
        path = self.store/(launch.record['request_id']+'.log')
        path.write_text(log + '检测到更新包中的主程序入口：m9a.exe\n当前 MFA 进程即将退出。\n'
                        '启动参数：数量=0，内容=[]\n程序版本：v2.16.5-beta.1\n', encoding='utf-8')
        with patch('games.m9a.related_processes', return_value=[456]) as probe, patch('games.mumu.shutdown_target') as close:
            observed = m9a.observe(launch, self.store, auto_cleanup=True)
            self.assertEqual(observed['session_status'], 'waiting_agents')
            self.assertIn('PID 456', observed['execution_end']['reason'])
            self.assertIn('未与本次入口关联', observed['diagnostic'])
            self.assertIsNotNone(m9a.active_request(self.store))
            probe.return_value = []
            observed = m9a.observe(launch, self.store, auto_cleanup=True)
            self.assertEqual(observed['session_status'], 'ended')
            self.assertEqual(observed['state'], 'unknown')
            self.assertEqual(observed['emulator_shutdown']['status'], 'blocked')
            self.assertIsNotNone(m9a.active_request(self.store))
            close.assert_not_called()

    def test_owned_exit_releases_without_shutdown_even_when_trace_is_unverified(self):
        launch, _ = self.launch(close_mumu=False)
        launch.process.poll.return_value = 1
        log = self.session_trace(launch).replace('应用已关闭', '未知结束')
        (self.store/(launch.record['request_id']+'.log')).write_bytes(log.replace('\n', '\r\n').encode('utf-8'))
        with patch('games.mumu.shutdown_target') as close:
            observed = m9a.observe(launch, self.store, auto_cleanup=True)
            close.assert_not_called()
        self.assertEqual(observed['upstream_outcome'], 'unknown')
        self.assertEqual(observed['state'], 'unknown')
        self.assertTrue(observed['protection_released'])
        self.assertIsNone(m9a.active_request(self.store))

    def test_unverified_handle_allows_manual_probe_only_and_keeps_occupied_guard(self):
        launch = self.launch_with_target()
        launch.process.poll.side_effect = OSError('handle unavailable')
        self.session.launch, self.session.record, self.session.busy = launch, launch.record, True
        self.session.timer.start()
        self.session.poll()
        self.wait()
        self.assertFalse(self.session.timer.isActive())
        self.assertIn('句柄或身份无法核实', self.session.message)
        self.assertTrue(self.session.can_release)
        self.assertFalse(self.session.can_close_mumu)
        with patch('games.m9a.related_processes', return_value=[456]) as probe, patch('games.mumu.shutdown_target') as close:
            self.assertFalse(self.session.close_mumu())
            self.assertTrue(self.session.release())
            self.wait()
            self.assertTrue(self.session.busy)
            self.assertIsNotNone(m9a.active_request(self.store))
            probe.return_value = []
            self.assertTrue(self.session.release())
            self.wait()
            close.assert_not_called()
        self.assertFalse(self.session.busy)
        self.assertIsNone(m9a.active_request(self.store))
        self.assertEqual(self.session.record['state'], 'unknown')

    def test_recovery_buttons_stay_disabled_through_passive_polls_until_idle(self):
        launch = self.launch_with_target()
        launch.process.poll.return_value = None
        self.session.launch, self.session.record, self.session.busy = launch, launch.record, True
        window = MainWindow(settings_path=self.root/'settings.json', m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.zzz_session.shutdown)
        self.addCleanup(window.deleteLater)
        window.show_detail('1999')
        observed = []
        def buttons():
            return (window.m9a_query.isEnabled(), window.m9a_manual_close.isEnabled())
        self.session.result_ready.connect(lambda _: observed.append(buttons()))
        self.session.timer.start(8)
        with patch('games.m9a.related_processes', return_value=[456]) as probe:
            for code in (None, 0):
                launch.process.poll.return_value = code
                expected_polls = len(observed) + 2
                deadline = time.monotonic() + 2
                while len(observed) < expected_polls and time.monotonic() < deadline:
                    APP.processEvents()
                    # 其他游戏刷新也会重算按钮状态。
                    window.update_controls()
                    self.assertEqual(buttons(), (False, False))
                    time.sleep(.003)
                self.assertGreaterEqual(len(observed), expected_polls)
            self.assertEqual(set(observed), {(False, False)})
            probe.return_value = []
            deadline = time.monotonic() + 2
            while self.session.timer.isActive() and time.monotonic() < deadline:
                APP.processEvents()
                time.sleep(.003)
        self.assertFalse(self.session.timer.isActive())
        self.assertEqual(buttons(), (True, True))
        self.assertTrue(self.session.busy)  # 收尾证据不足，仍待人工核对。

    def launch_with_target(self):
        saved = dict(manager=str(self.root/'MuMuManager.exe'), serial='127.0.0.1:54321', index='0', identity='fixture')
        with patch('games.m9a.capture_mumu_target', return_value=saved):
            launch, _ = self.launch()
        launch.process.poll.return_value = 0
        return launch

    def test_manual_close_requires_snapshot_and_rechecks_occupancy(self):
        launch = self.launch_with_target()
        rid = launch.record['request_id']
        with patch('games.m9a.related_processes', return_value=[99]), patch('games.mumu.shutdown_target') as close:
            with self.assertRaises(RuntimeError):
                m9a.close_after_confirmation(rid, self.store)
            close.assert_not_called()
        def try_close(target, *, before_shutdown):
            # 首次检查后出现新的执行占用，也不能由人工确认绕过。
            with patch('games.m9a.related_processes', return_value=[100]):
                with self.assertRaises(RuntimeError):
                    before_shutdown()
            return dict(status='unknown', reason='新的执行占用，未关闭')
        with patch('games.mumu.shutdown_target', side_effect=try_close):
            result = m9a.close_after_confirmation(rid, self.store)
        self.assertEqual(result['emulator_shutdown']['status'], 'unknown')
        self.assertIsNotNone(m9a.active_request(self.store))
        record_path = self.store/(rid+'.json')
        record = json.loads(record_path.read_text(encoding='utf-8'))
        record.pop('mumu_target')
        record_path.write_text(json.dumps(record), encoding='utf-8')
        with patch('games.mumu.shutdown_target') as close, self.assertRaises(ValueError):
            m9a.close_after_confirmation(rid, self.store)
        close.assert_not_called()

    def test_manual_close_failure_is_separate_and_keeps_guard(self):
        launch = self.launch_with_target()
        rid = launch.record['request_id']
        with patch('games.mumu.shutdown_target', return_value=dict(status='failed', reason='fixture failure')):
            result = m9a.close_after_confirmation(rid, self.store)
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(result['session_status'], 'ended')
        self.assertEqual(result['emulator_shutdown']['status'], 'failed')
        self.assertEqual(m9a.read_history(self.store)[0]['emulator_shutdown']['status'], 'failed')
        self.assertIsNotNone(m9a.active_request(self.store))

    def test_gui_manual_close_background_and_result_history(self):
        launch = self.launch_with_target()
        self.session.launch, self.session.record, self.session.busy = launch, launch.record, True
        window = MainWindow(settings_path=self.root/'settings.json', m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.deleteLater)
        window.show_detail('1999')
        self.session.poll()
        self.wait()
        self.assertTrue(window.m9a_manual_close.isEnabled())
        def close(target, *, before_shutdown):
            before_shutdown()
            self.assertEqual(target.index, '0')
            time.sleep(.12)
            return dict(status='stopped', reason='fixture stopped')
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(1))
        timer.start(5)
        with patch.object(window, 'detail_message', return_value=True), patch(
                'games.mumu.shutdown_target', side_effect=close) as shutdown:
            window.confirm_close_mumu()
            self.wait()
        timer.stop()
        self.assertGreater(len(ticks), 2)
        shutdown.assert_called_once()
        self.assertIn('已关闭', window.log.toPlainText())
        self.assertIn('结果未知', window.m9a_status.toolTip())
        self.assertFalse(window.m9a_manual_close.isEnabled())
        self.assertTrue(self.session.busy)
        result = m9a.observe(self.session.launch, self.store)
        self.assertEqual(result['emulator_shutdown']['status'], 'stopped')

    def test_restart_requires_manual_end_and_cannot_close_legacy_target(self):
        launch, _ = self.launch()
        # 显式构造早期无目标快照的记录，不能依赖测试目录缺少安装文件。
        launch.record.pop('mumu_target')
        m9a._write(self.store/(launch.record['request_id']+'.json'), launch.record)
        m9a._write(self.store/'active.json', launch.record)
        other = M9ASession(store=self.store)
        self.addCleanup(other.shutdown)
        self.assertTrue(other.busy)
        self.assertIsNone(other.launch)
        self.assertEqual(other.record.get('session_status'), 'unknown')
        with patch('games.mumu.shutdown_target') as close:
            other.close_mumu()
            end = time.monotonic() + 3
            while other.pending and time.monotonic() < end:
                APP.processEvents()
                time.sleep(.005)
            APP.processEvents()
            close.assert_not_called()
        self.assertTrue(other.busy)
        self.assertIn('身份', other.message)

    def test_gui_start_request_and_disabled_stop_then_manual_release(self):
        window = MainWindow(settings_path=self.root/'settings.json', m9a_session=self.session)
        self.addCleanup(window.session.shutdown)
        self.addCleanup(window.deleteLater)
        window.show_detail('1999')
        self.wait()  # 页面只读预览完成后才启动
        self.session.profile = m9a.inspect_profile(self.exe)
        window.update_controls()
        process = Mock(pid=123, poll=Mock(return_value=None))
        with patch.object(window, 'detail_message', return_value=True), patch(
                'games.m9a.related_processes', return_value=[]), patch('games.m9a.subprocess.Popen', return_value=process) as start:
            window.start_m9a()
            self.assertFalse(self.session.start())
            self.wait()
        start.assert_called_once()
        self.assertTrue(self.session.busy)
        self.assertTrue(window.stop_button.isEnabled())
        with patch('ui.session.sr.request_control') as control:
            window.stop_task()
            control.assert_not_called()
        self.assertFalse(window.m9a_start.isEnabled())
        (self.store/(self.session.record['request_id'] + '.log')).write_text(
            '启动任务被拒绝：未选择连接目标', encoding='utf-8')
        self.session.poll()
        self.wait()
        self.assertIn('未选择连接目标', window.m9a_status.toolTip())
        self.assertTrue(self.session.busy)
        process.poll.return_value = 0
        self.session.poll()
        self.wait()
        self.assertTrue(self.session.busy)
        self.assertIn('结果未知', window.m9a_status.toolTip())
        self.assertIn('模拟器关闭：未关闭', window.log.toPlainText())
        self.assertEqual(m9a.read_history(self.store)[0]['state'], 'unknown')
        with patch.object(window, 'detail_message', return_value=True), patch(
                'games.m9a.related_processes', return_value=[]):
            window.query_m9a()
            self.wait()
        self.assertFalse(self.session.busy)
        self.assertIsNone(self.session.profile)
        self.assertIn('未知', window.log.toPlainText())
        self.assertTrue(window.m9a_start.isEnabled())  # 下次启动自动重新前检


if __name__ == '__main__':
    unittest.main()
