import ctypes
from ctypes import wintypes as w
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from config import load_settings, save_settings
from games import game_window, starrail as sr, starrail_close as closing
from ui.data import save_game_close, read_game_close, history_files

ID = '20300102-100000-0003'
FILETIME = 134388728833661015


class CloseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.game = self.root/'StarRail.exe'
        self.game.write_bytes(b'fixture')
        self.cli = self.root/'m7a.exe'
        self.cli.write_bytes(b'fixture')
        (self.root/'config.yaml').write_text('fixture')
        (self.root/'assets/config').mkdir(parents=True)
        (self.root/'assets/config/version.txt').write_text('v2026.10.31')
        self.context = dict(enabled=True, status='waiting', path=str(self.game.resolve()))
        self.target = dict(status='captured', path=str(self.game.resolve()), pid=12, created='639299960833661015')
        self.raw = dict(schema=1, run_id=ID, task='routine', status='running', pid=42, pid_create_time=99)
        self.worker = 'alive'
        for mock in [patch('games.game_window.subprocess.run', side_effect=AssertionError('禁止真实进程')),
                     patch.object(ctypes, 'WinDLL', side_effect=AssertionError('禁止真实进程终止'), create=True),
                     patch('games.starrail_close.sr.read_run_record', side_effect=lambda *a: sr.map_run_record(self.raw, ID)),
                     patch('games.starrail_close.sr.query_status', return_value=sr.CommandResult((), 0,
                         data=dict(active_run=None, recent_runs=[], game_path=str(self.game), cloud_game_enable=False))),
                     patch('ui.data.ARCHIVE_ROOT', self.root/'archive')]:
            mock.start()
            self.addCleanup(mock.stop)

    def follow(self, context=None, *, close_safety='', worker_state=None, **kwargs):
        snapshot = dict(run_id=ID, state=sr.STATES.get(self.raw['status'], 'unknown'),
                        close_safety=close_safety)
        return closing.follow(self.cli, ID, snapshot, context or self.context,
                              worker_state=worker_state or (lambda raw: self.worker), **kwargs)

    def terminal(self, status='success', code=0):
        self.raw.update(status=status, exit_code=code, ended_at='2026-11-08T17:00:00+08:00')
        self.worker = 'exited'

    def captured(self):
        with patch('games.game_window._powershell', return_value=self.target):
            return self.follow()

    def kernel(self, *, pid=12, created=FILETIME, path=None, waits=(258, 258, 0)):
        kernel = Mock()
        kernel.OpenProcess.return_value = 17
        kernel.GetProcessId.return_value = pid
        kernel.WaitForSingleObject.side_effect = waits
        def times(handle, start, *_):
            value = ctypes.cast(start, ctypes.POINTER(w.FILETIME)).contents
            value.dwLowDateTime, value.dwHighDateTime = created & 0xffffffff, created >> 32
            return True
        def image(handle, flags, buffer, size):
            buffer.value = str(path or self.game)
            return True
        kernel.GetProcessTimes.side_effect = times
        kernel.QueryFullProcessImageNameW.side_effect = image
        kernel.TerminateProcess.return_value = True
        return kernel

    def after_timeout(self, kernel, **kwargs):
        with patch('games.game_window._powershell', return_value=dict(
                status='unknown', reason='等待退出超时', close_timed_out=True)) as ordinary, patch.object(
                ctypes, 'WinDLL', return_value=kernel):
            result = self.follow(dict(self.context, target=self.target), **kwargs)
        ordinary.assert_called_once()
        return result

    def test_cleanup_defaults_on_and_preserves_legacy_file(self):
        path = self.root/'settings.json'
        self.assertTrue(load_settings(path)['close_game'])
        path.write_text(json.dumps(dict(cli=str(self.cli), task='routine')))
        self.assertTrue(load_settings(path)['close_game'])
        save_settings(self.cli, path=path, close_game=False)
        self.assertTrue(load_settings(path)['close_game'])
        self.assertFalse(json.loads(path.read_text(encoding='utf-8'))['close_game'])

    def test_safe_current_run_closes_captured_target_once(self):
        context = self.captured()
        self.terminal()
        with patch('games.game_window._powershell', return_value=dict(status='closed', reason='原进程退出')) as call:
            result = self.follow(context)
            self.follow(result)
        call.assert_called_once()
        self.assertEqual(call.call_args.args[0]['action'], 'close')
        self.assertEqual(call.call_args.args[0]['pid'], 12)
        self.assertTrue(call.call_args.args[0]['verify_window'])
        self.assertTrue(call.call_args.args[0]['verify_dispatch'])
        self.assertEqual(call.call_args.args[0]['exit_timeout_ms'], 8000)
        self.assertEqual(result['status'], 'closed')
        self.assertEqual(result['method'], 'graceful')
        save_game_close(self.cli, ID, result)
        self.assertEqual(read_game_close(self.root, ID)['method'], 'graceful')
        self.assertIsNone(read_game_close(self.root, '20300102-100000-aaaa'))
        self.assertEqual(history_files(self.root), {})  # sidecar不冒充上游执行历史。
        self.assertIn('CloseMainWindow()', game_window.SCRIPT)
        self.assertIn('WaitForExit', game_window.SCRIPT)
        self.assertNotIn('Stop-Process', game_window.SCRIPT)

    def test_disabled_failure_stop_unknown_and_live_worker_never_close(self):
        context = dict(self.context, target=self.target)
        with patch('games.game_window._powershell') as call:
            for state, code in [('failed', 1), ('stopped', 6), ('aborted', 1), ('interrupted', 1), ('invalid', 0)]:
                self.terminal(state, code)
                self.follow(context)
            self.terminal()
            self.follow(dict(context, enabled=False, status='disabled'))
            self.worker = 'alive'
            self.assertEqual(self.follow(context)['status'], 'waiting')
            self.worker = 'unknown'
            self.assertEqual(self.follow(context)['status'], 'waiting')
            self.follow(context, stopped=True)
        call.assert_not_called()

    def test_identity_mismatch_or_access_denied_and_timeout_no_retry(self):
        context = self.captured()
        self.terminal()
        for response in [dict(status='blocked', reason='进程身份不匹配'), dict(status='unknown', reason='等待退出超时')]:
            with self.subTest(response=response), patch('games.game_window._powershell', return_value=response) as call:
                result = self.follow(context)
                self.follow(result)
                self.assertEqual(result['status'], response['status'])
                self.assertIn(response['reason'], result['reason'])
                call.assert_called_once()

    def test_explicit_grace_timeout_terminates_and_waits_on_verified_handle(self):
        self.terminal()
        kernel = self.kernel()
        result = self.after_timeout(kernel)
        self.assertEqual((result['status'], result['method']), ('closed', 'forced'))
        kernel.OpenProcess.assert_called_once_with(0x101001, False, self.target['pid'])
        kernel.TerminateProcess.assert_called_once_with(17, 1)
        kernel.WaitForSingleObject.assert_called_with(17, 10000)
        kernel.CloseHandle.assert_called_once_with(17)
        self.follow(result)
        kernel.TerminateProcess.assert_called_once()
        save_game_close(self.cli, ID, result)
        self.assertEqual(read_game_close(self.root, ID)['method'], 'forced')

    def test_pending_exit_is_not_success_and_late_normal_exit_skips_termination(self):
        self.terminal()
        kernel = self.kernel(waits=(258, 258, 258))
        result = self.after_timeout(kernel)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('10 秒内未确认', result['reason'])
        self.assertNotIn('method', result)
        kernel.TerminateProcess.assert_called_once()
        kernel = self.kernel(waits=(258, 0))
        result = self.after_timeout(kernel)
        self.assertEqual((result['status'], result['method']), ('closed', 'graceful'))
        kernel.TerminateProcess.assert_not_called()

    def test_termination_or_exit_wait_error_does_not_confirm_close(self):
        self.terminal()
        kernel = self.kernel()
        kernel.TerminateProcess.return_value = False
        with patch.object(ctypes, 'get_last_error', return_value=5, create=True):
            result = self.after_timeout(kernel)
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('终止请求失败（WinError 5）', result['reason'])
        kernel.TerminateProcess.assert_called_once()

        kernel = self.kernel(waits=(258, 258, 0xffffffff))
        with patch.object(ctypes, 'get_last_error', return_value=6, create=True):
            result = self.after_timeout(kernel)
        self.assertEqual(result['status'], 'unknown')
        self.assertIn('等待原游戏进程失败（WinError 6）', result['reason'])
        self.assertNotIn('method', result)
        kernel.TerminateProcess.assert_called_once()

    def test_fallback_refuses_pid_path_time_or_permission_mismatch(self):
        self.terminal()
        for changed, reason in ((dict(pid=99), 'PID 不匹配'), (dict(created=FILETIME+1), '创建时间不匹配'),
                                (dict(path=self.root/'other'/'StarRail.exe'), '路径不匹配')):
            with self.subTest(changed=changed):
                kernel = self.kernel(**changed)
                result = self.after_timeout(kernel)
                self.assertEqual(result['status'], 'blocked')
                self.assertIn(reason, result['reason'])
                kernel.TerminateProcess.assert_not_called()
                kernel.CloseHandle.assert_called_once_with(17)
        kernel = self.kernel()
        kernel.OpenProcess.return_value = None
        with patch.object(ctypes, 'get_last_error', return_value=5, create=True):
            self.assertIn('WinError 5', self.after_timeout(kernel)['reason'])
        kernel.TerminateProcess.assert_not_called()

    def test_fallback_rechecks_occupancy_and_stop_after_grace_period(self):
        self.terminal()
        idle = dict(active_run=None, recent_runs=[], game_path=str(self.game))
        for status in (dict(idle, active_run={'run_id': 'other'}), dict(idle, recent_runs=[{'status': 'running'}]),
                       dict(idle, recent_runs=None)):
            kernel = self.kernel()
            with patch.object(sr, 'query_status', side_effect=[sr.CommandResult((), 0, data=idle),
                                                               sr.CommandResult((), 0, data=status)]):
                self.assertEqual(self.after_timeout(kernel)['status'], 'blocked')
            kernel.TerminateProcess.assert_not_called()
        kernel = self.kernel()
        result = self.after_timeout(kernel, may_close=Mock(side_effect=[True, False]))
        self.assertIn('已请求停止', result['reason'])
        kernel.TerminateProcess.assert_not_called()

    def test_fallback_refuses_worker_status_change_after_grace_period(self):
        self.terminal()
        kernel = self.kernel()
        result = self.after_timeout(kernel, worker_state=Mock(side_effect=['exited', 'exited', 'unknown']))
        self.assertIn('worker 复核失败', result['reason'])
        kernel.TerminateProcess.assert_not_called()

    def test_current_failure_or_missing_safety_keeps_game(self):
        context = self.captured()
        self.terminal()
        with patch('games.game_window._powershell') as call:
            for reason in ('本次日志记录了错误', None):
                result = self.follow(context, close_safety=reason)
                self.assertEqual(result['status'], 'blocked')
                self.assertIn(reason or '安全证据未确认', result['reason'])
        call.assert_not_called()

    def test_stop_requested_during_final_checks_prevents_window_close(self):
        context = self.captured()
        self.terminal()
        stopped = False
        def query(*args):
            nonlocal stopped
            stopped = True
            return sr.CommandResult((), 0, data=dict(active_run=None, recent_runs=[], game_path=str(self.game)))
        with patch('games.starrail_close.sr.query_status', side_effect=query), patch('games.game_window._powershell') as call:
            result = self.follow(context, may_close=lambda: not stopped)
        self.assertIn('已请求停止', result['reason'])
        call.assert_not_called()

    def test_no_late_capture_or_other_active_run_or_wrong_game(self):
        self.terminal()
        with patch('games.game_window._powershell') as call:
            self.assertEqual(self.follow()['status'], 'blocked')
        call.assert_not_called()
        self.raw['status'] = 'running'
        self.worker = 'alive'
        context = self.captured()
        self.terminal()
        with patch('games.starrail_close.sr.query_status', return_value=sr.CommandResult((), 0, data=dict(active_run=dict(run_id='other')))), patch(
                'games.game_window._powershell') as call:
            self.assertEqual(self.follow(context)['status'], 'blocked')
        call.assert_not_called()
        with self.assertRaises(ValueError):
            closing.check_target(self.root/'March7th Assistant.exe')
