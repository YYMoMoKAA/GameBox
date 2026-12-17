import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from games import game_window


FAKE_PROCESS = r'''
function Get-Process {
    [CmdletBinding()]
    param($Name)
    if ($Name -ne 'ZenlessZoneZero') { throw 'unexpected game' }
    $fixture=$env:WINDOW_FIXTURE | ConvertFrom-Json
    $p=[pscustomobject]@{
        Handle=[IntPtr]1; Path=$fixture.path; Id=$fixture.pid; HasExited=$false
        StartTime=[DateTime]::new([long]$fixture.created,[DateTimeKind]::Utc)
        ExitAfterMs=$fixture.exit_after_ms
        MainWindowHandle=if ($fixture.main_window) { [IntPtr][long]$fixture.main_window } else { [IntPtr]123 }
    }
    $p | Add-Member ScriptMethod Refresh {}
    $p | Add-Member ScriptMethod CloseMainWindow {
        [IO.File]::AppendAllText($env:WINDOW_TRACE,'close')
        return $env:WINDOW_OUTCOME -ne 'blocked'
    }
    $p | Add-Member ScriptMethod WaitForExit {
        [IO.File]::AppendAllText($env:WINDOW_TRACE,';wait')
        if ($null -ne $this.ExitAfterMs) { return $this.ExitAfterMs -le $args[0] }
        return $env:WINDOW_OUTCOME -ne 'unknown'
    }
    $p
}
'''


@unittest.skipUnless(os.name == 'nt', 'requires Windows PowerShell')
class GameWindowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ZenlessZoneZero.exe'
        self.path.touch()
        self.trace = Path(tmp.name) / 'trace'
        self.target = dict(path=str(self.path), pid=123, created='639297436058862790')

    def close(self, *, observed=None, owner=123, outcome='closed', verify_dispatch=False,
              bound_window=None, capture=False, is_root=True, **options):
        native = ('[DllImport("user32.dll")]\n'
                  'public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);')
        self.assertIn(native, game_window.SCRIPT)
        simulated = game_window.SCRIPT.replace(
            native, 'public static uint GetWindowThreadProcessId(IntPtr window, out uint processId) '
                    f'{{ processId = {owner}; return 1; }}')
        simulated = simulated.replace(
            '[DllImport("user32.dll")]\npublic static extern IntPtr GetAncestor(IntPtr window, uint flags);',
            'public static IntPtr GetAncestor(IntPtr window, uint flags) { return '
            + ('window; }' if is_root else 'IntPtr.Zero; }'))
        simulated = simulated.replace(
            '[DllImport("user32.dll")]\npublic static extern bool IsWindowEnabled(IntPtr window);',
            'public static bool IsWindowEnabled(IntPtr window) { return true; }')
        simulated = simulated.replace(
            '[DllImport("user32.dll", ExactSpelling = true, SetLastError = true)]\n'
            'private static extern bool PostMessageW(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);',
            'private static bool PostMessageW(IntPtr window, uint message, IntPtr wParam, IntPtr lParam) {\n'
            '    System.IO.File.AppendAllText(Environment.GetEnvironmentVariable("WINDOW_TRACE"), "wm_close");\n'
            '    return window == (IntPtr)123 && message == 0x0010 && '
            'Environment.GetEnvironmentVariable("WINDOW_OUTCOME") != "blocked";\n}')
        start = simulated.index('[DllImport("kernel32.dll"')
        end = simulated.index("\n'@", start)
        simulated = simulated[:start] + '''
public static string Read(IntPtr process) {
    string path = Environment.GetEnvironmentVariable("WINDOW_IMAGE");
    if (String.IsNullOrEmpty(path)) throw new UnauthorizedAccessException("access denied");
    return path;
}''' + simulated[end:]
        self.assertNotIn('extern', simulated)
        with patch.object(game_window, 'SCRIPT', FAKE_PROCESS + simulated), patch.dict(os.environ, {
            'WINDOW_FIXTURE': json.dumps(observed or self.target),
            'WINDOW_IMAGE': (observed or self.target)['path'],
            'WINDOW_TRACE': str(self.trace),
            'WINDOW_OUTCOME': outcome,
        }):
            target = None if capture else dict(self.target)
            if target is not None and bound_window is not None:
                target['window'] = bound_window
            return game_window.check_target(self.path, self.path.name, target=target, verify_window=not capture,
                                            verify_dispatch=verify_dispatch, bound_window=bound_window, **options)

    def test_live_path_pid_creation_or_window_owner_mismatch_never_sends_close(self):
        for key, value, reason in (('path', r'D:\other\ZenlessZoneZero.exe', '路径不匹配'),
                                   ('pid', 321, '身份变化'),
                                   ('created', '639297436058862791', '身份变化'),
                                   ('owner', 999, '窗口归属')):
            with self.subTest(key=key):
                result = self.close(owner=value) if key == 'owner' else self.close(observed=dict(self.target, **{key: value}))
                self.assertEqual(result['status'], 'blocked')
                self.assertIn(reason, result['reason'])
                self.assertFalse(self.trace.exists())

    def test_normal_window_close_only_confirms_success_after_exit(self):
        for outcome, trace in (('closed', 'close;wait'), ('blocked', 'close'), ('unknown', 'close;wait')):
            with self.subTest(outcome=outcome):
                self.trace.write_text('', encoding='ascii')
                self.assertEqual(self.close(outcome=outcome)['status'], outcome)
                self.assertEqual(self.trace.read_text(encoding='ascii'), trace)

    def test_timed_wait_on_original_process(self):
        for delay, status in ((1, 'closed'), (15000, 'closed'), (20001, 'unknown')):
            with self.subTest(delay=delay):
                result = self.close(observed=dict(self.target, exit_after_ms=delay), bound_window=123,
                                    exit_timeout=20, record_wait=True)
                self.assertEqual(result['status'], status)
                self.assertEqual(result['wait_limit_ms'], 20000)
                self.assertEqual(result['wait_result'], 'exited' if status == 'closed' else 'timeout')
                self.assertTrue(result['dispatched_at'])
                self.assertLess(result['wait_elapsed_ms'], 20000)  # Mock wait returns immediately.
        default = self.close(observed=dict(self.target, exit_after_ms=15000))
        self.assertEqual(default['status'], 'unknown')
        self.assertNotIn('wait_limit_ms', default)

    def test_timeout_flag_requires_a_sent_close_and_expired_wait(self):
        self.assertNotIn('close_timed_out', self.close(outcome='unknown'))
        self.trace.write_text('', encoding='ascii')
        self.assertTrue(self.close(outcome='unknown', verify_dispatch=True)['close_timed_out'])
        self.assertEqual(self.trace.read_text(encoding='ascii'), 'wm_close;wait')
        self.trace.write_text('', encoding='ascii')
        denied = self.close(outcome='blocked', verify_dispatch=True)
        self.assertEqual(denied['status'], 'blocked')
        self.assertNotIn('close_timed_out', denied)
        self.assertEqual(self.trace.read_text(encoding='ascii'), 'wm_close')

    def test_bound_window_uses_logged_handle_instead_of_main_window_heuristic(self):
        observed = dict(self.target, main_window=456)
        self.assertEqual(self.close(observed=observed, bound_window=123, capture=True),
                         dict(self.target, status='captured', window=123))
        for guard in (dict(owner=222), dict(is_root=False)):
            with self.subTest(guard=guard):
                self.assertEqual(self.close(observed=observed, bound_window=123, **guard)['status'], 'blocked')
                self.assertFalse(self.trace.exists())
        self.assertEqual(self.close(observed=observed, bound_window=123)['status'], 'closed')
        self.assertEqual(self.trace.read_text(encoding='ascii'), 'wm_close;wait')

    def test_bound_window_image_diagnostics(self):
        for path, detail in ((r'D:\other\game.exe', '实际路径=D:\\other\\game.exe'), ('', 'access denied')):
            with self.subTest(path=path):
                result = self.close(observed=dict(self.target, path=path), bound_window=123, capture=True)
                self.assertEqual(result['status'], 'blocked')
                for expected in (detail, 'PID=123', 'HWND=123', str(self.path)):
                    self.assertIn(expected, result['reason'])
                self.assertFalse(self.trace.exists())
