"""只测试单实例控制底层，不冒充 M9A 自然结束验收；禁止真实命令。"""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from games import mumu


class MuMuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manager = self.root/'shell/MuMuManager.exe'
        self.manager.parent.mkdir()
        self.manager.write_bytes(b'fixture')
        self.adb = self.manager.parent/'adb.exe'
        self.adb.write_bytes(b'fixture')
        self.config = self.root/'vms/player-7/configs/vm_config.json'
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps({'vm': {'ginstance': 'fixture-id', 'nat': {
            'port_forward': {'adb': {'host_port': '17001'}}}}}), encoding='utf-8')
        self.serial = '127.0.0.1:17001'
        self.info = dict(index='7', name='fixture', error_code=0, created_timestamp=123,
                         is_process_started=True, is_android_started=True)
        self.mock = patch('games.mumu.subprocess.run', side_effect=AssertionError('禁止真实命令'))
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def reply(self, info=None, code=0):
        return subprocess.CompletedProcess([], code, json.dumps(info or self.info).encode(), b'')

    def target(self):
        with patch('games.mumu._run', return_value=self.reply()):
            return mumu.inspect_target(self.manager, self.serial)[0]

    def test_port_mapping_and_identity_use_real_query_not_fixed_index(self):
        with patch('games.mumu._run', return_value=self.reply()) as query:
            target, _ = mumu.inspect_target(self.manager, self.serial)
        self.assertEqual(target.index, '7')
        self.assertEqual(query.call_args.args[1], ['info', '-v', '7'])
        with self.assertRaises(ValueError):
            mumu.inspect_target(self.manager, '127.0.0.1:9999')
        self.info['index'] = '8'
        with patch('games.mumu._run', return_value=self.reply()), self.assertRaises(ValueError):
            mumu.inspect_target(self.manager, self.serial)

    def test_cold_start_allows_new_runtime_id_but_shutdown_keeps_runtime_guard(self):
        runtime = self.target()
        with patch('games.mumu._run', return_value=self.reply()):
            target, _ = mumu.inspect_target(self.manager, self.serial, for_startup=True)
        info = dict(self.info, is_process_started=False, is_android_started=False)
        controls = []
        def manager(manager, args, timeout=10):
            if args[0] == 'control':
                controls.append(args)
                data = json.loads(self.config.read_text(encoding='utf-8'))
                data['vm']['ginstance'] = 'new-runtime-after-boot'
                self.config.write_text(json.dumps(data), encoding='utf-8')
                info.update(is_process_started=True, is_android_started=True)
            return self.reply(info)
        with patch('games.mumu._run', side_effect=manager), patch('games.mumu.subprocess.run',
                return_value=subprocess.CompletedProcess([], 0, b'device\n', b'')):
            result = mumu.ensure_ready(target, self.adb)
            current, _ = mumu.inspect_target(self.manager, self.serial)
            stable, _ = mumu.inspect_target(self.manager, self.serial, for_startup=True)
            refused = mumu.shutdown_target(runtime)
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(controls, [['control', '-v', '7', 'launch']])
        self.assertEqual(stable, target)
        self.assertNotEqual(current.identity, runtime.identity)
        self.assertEqual(refused['status'], 'unknown')

    def test_startup_identity_still_rejects_replaced_instance_port_or_manager(self):
        with patch('games.mumu._run', return_value=self.reply()):
            target, _ = mumu.inspect_target(self.manager, self.serial, for_startup=True)
        original = self.config.read_bytes()
        for change in ['creation', 'port', 'manager']:
            with self.subTest(change=change):
                self.config.write_bytes(original)
                self.manager.write_bytes(b'fixture')
                info = dict(self.info)
                if change == 'creation':
                    info['created_timestamp'] += 1
                elif change == 'port':
                    data = json.loads(original)
                    data['vm']['nat']['port_forward']['adb']['host_port'] = '17002'
                    self.config.write_text(json.dumps(data), encoding='utf-8')
                else:
                    self.manager.write_bytes(b'replaced manager')
                with patch('games.mumu._run', return_value=self.reply(info)) as control:
                    with self.assertRaises(ValueError):
                        mumu.ensure_ready(target, self.adb)
                self.assertFalse(any(c.args[1][0] == 'control' for c in control.call_args_list))

    def test_lowlevel_shutdown_once_and_verify_both_stopped_flags(self):
        target = self.target()
        stopped = dict(self.info, is_process_started=False, is_android_started=False)
        with patch('games.mumu._run', side_effect=[self.reply(), self.reply(), self.reply(stopped)]) as run:
            result = mumu.shutdown_target(target)
        self.assertEqual(result['status'], 'stopped')
        self.assertEqual(run.call_args_list[1].args[1], ['control', '-v', '7', 'shutdown'])
        self.assertEqual(len(run.call_args_list), 3)

    def test_already_stopped_no_control(self):
        target = self.target()
        stopped = dict(self.info, is_process_started=False, is_android_started=False)
        with patch('games.mumu._run', return_value=self.reply(stopped)) as run:
            result = mumu.shutdown_target(target)
        self.assertEqual(result['status'], 'already_stopped')
        self.assertEqual(run.call_count, 1)

    def test_identity_changed_or_missing_never_shutdown(self):
        target = self.target()
        changed = dict(self.info, created_timestamp=999)
        with patch('games.mumu._run', return_value=self.reply(changed)) as run:
            self.assertEqual(mumu.shutdown_target(target)['status'], 'unknown')
            self.assertEqual(run.call_count, 1)
        self.config.unlink()
        self.assertEqual(mumu.shutdown_target(target)['status'], 'unknown')

    def test_command_failure_and_timeout_no_retry(self):
        target = self.target()
        for reply in [self.reply(code=1), subprocess.TimeoutExpired('fixture', 1)]:
            with self.subTest(reply=reply), patch('games.mumu._run', side_effect=[self.reply(), reply]) as run:
                result = mumu.shutdown_target(target)
                self.assertIn(result['status'], ['failed', 'unknown'])
                self.assertEqual(run.call_count, 2)
        with patch('games.mumu._run', return_value=self.reply()) as run, patch(
                'games.mumu.time.monotonic', side_effect=[0, 2]):
            result = mumu.shutdown_target(target, timeout=1)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('超时', result['reason'])
        self.assertEqual(run.call_count, 3)

    def test_ambiguous_port_mapping_is_rejected(self):
        other = self.root/'vms/player-8/configs/vm_config.json'
        other.parent.mkdir(parents=True)
        other.write_bytes(self.config.read_bytes())
        with self.assertRaises(ValueError):
            mumu.inspect_target(self.manager, self.serial)

    def test_last_occupancy_check_can_block_command(self):
        target = self.target()
        def occupied():
            raise RuntimeError('Agent still active')
        with patch('games.mumu._run', return_value=self.reply()) as run:
            result = mumu.shutdown_target(target, before_shutdown=occupied)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('Agent', result['reason'])
        self.assertEqual(run.call_count, 1)

    def test_launch_exact_target_once_then_wait_for_android_and_adb(self):
        target = self.target()
        off = dict(self.info, is_process_started=False, is_android_started=False)
        boot = dict(self.info, is_android_started=False)
        sequence = [(target, i) for i in [off, boot, self.info, self.info]]
        with patch('games.mumu.inspect_target', side_effect=sequence), patch(
                'games.mumu._run', return_value=self.reply()) as control, patch(
                'games.mumu.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'device\r\n', b'')) as adb, patch(
                'games.mumu.time.sleep'):
            result = mumu.ensure_ready(target, self.adb)
        self.assertEqual(result['status'], 'ready')
        self.assertTrue(result['launched'])
        control.assert_called_once()
        self.assertEqual(control.call_args.args[1], ['control', '-v', '7', 'launch'])
        self.assertEqual([c.args[0][1:] for c in adb.call_args_list],
                         [['connect', self.serial], ['-s', self.serial, 'get-state']])

    def test_running_instance_reused_and_online_is_not_connection_receipt(self):
        target = self.target()
        with patch('games.mumu.inspect_target', return_value=(target, self.info)), patch(
                'games.mumu._run') as control, patch('games.mumu.subprocess.run',
                side_effect=[subprocess.CompletedProcess([], 0, b'connected', b''),
                             subprocess.CompletedProcess([], 0, b'device\n', b'')]):
            result = mumu.ensure_ready(target, self.adb)
        control.assert_not_called()
        self.assertFalse(result['launched'])

    def test_android_or_adb_timeout_never_means_ready(self):
        target = self.target()
        for android in [False, True]:
            with self.subTest(android=android):
                clock = [0.0]
                def advance(seconds):
                    clock[0] += seconds
                info = dict(self.info, is_android_started=android)
                with patch('games.mumu.inspect_target', return_value=(target, info)), patch(
                        'games.mumu.time.monotonic', side_effect=lambda: clock[0]), patch(
                        'games.mumu.time.sleep', side_effect=advance), patch('games.mumu._run') as control, patch(
                        'games.mumu.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'offline\n', b'')) as adb:
                    with self.assertRaisesRegex(TimeoutError, '超时'):
                        mumu.ensure_ready(target, self.adb, timeout=12)
                control.assert_not_called()
                connects = [c for c in adb.call_args_list if c.args[0][1] == 'connect']
                self.assertEqual(len(connects), 3 if android else 0)

    def test_launch_failure_and_command_timeout_are_not_retried(self):
        target = self.target()
        off = dict(self.info, is_process_started=False, is_android_started=False)
        for failure in [self.reply(code=1), subprocess.TimeoutExpired('launch', 1)]:
            with self.subTest(failure=failure), patch('games.mumu.inspect_target', return_value=(target, off)), patch(
                    'games.mumu._run', side_effect=[failure]) as control, patch('games.mumu.subprocess.run') as adb:
                with self.assertRaises((RuntimeError, subprocess.TimeoutExpired)):
                    mumu.ensure_ready(target, self.adb)
            control.assert_called_once()
            adb.assert_not_called()

    def test_adb_connection_receipt_and_offline_need_later_device_evidence(self):
        target = self.target()
        replies = [subprocess.CompletedProcess([], 0, b'connected to target', b''),
                   subprocess.CompletedProcess([], 1, b'', b'not found'),
                   subprocess.CompletedProcess([], 0, b'offline', b''),
                   subprocess.CompletedProcess([], 0, b'device', b'')]
        clock = [0.0]
        def advance(seconds):
            clock[0] += seconds
        with patch('games.mumu.inspect_target', return_value=(target, self.info)), patch(
                'games.mumu.subprocess.run', side_effect=replies) as adb, patch('games.mumu._run') as control, patch(
                'games.mumu.time.monotonic', side_effect=lambda: clock[0]), patch(
                'games.mumu.time.sleep', side_effect=advance):
            result = mumu.ensure_ready(target, self.adb, timeout=10)
        self.assertEqual(result['status'], 'ready')
        self.assertEqual(clock[0], 2)
        self.assertEqual(adb.call_count, 4)
        control.assert_not_called()

    def test_readiness_rejects_wrong_or_changed_identity_and_inconsistent_flags(self):
        target = self.target()
        changed = mumu.Target(target.manager, target.serial, '8', 'changed')
        cases = [[(changed, self.info)], [(target, self.info), (changed, self.info)],
                 [(target, self.info), (target, self.info), (changed, self.info)],
                 [(target, dict(self.info, is_process_started=False))]]
        for sequence in cases:
            with self.subTest(sequence=sequence), patch('games.mumu.inspect_target', side_effect=sequence), patch(
                    'games.mumu._run') as control, patch('games.mumu.subprocess.run',
                    return_value=subprocess.CompletedProcess([], 0, b'device', b'')):
                with self.assertRaises(ValueError):
                    mumu.ensure_ready(target, self.adb)
            control.assert_not_called()
        with self.assertRaises(ValueError):
            mumu.ensure_ready(target, self.root/'other/adb.exe')
