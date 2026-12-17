"""Exercise the Windows CMD chain with UAC and Conda replaced by test doubles."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / '启动器.cmd'
CONDA = r'%CONDA_EXE%'
ARGS = 'run --no-capture-output -n auto-game-two python main.py'
CHECK_ADMIN = '$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)'

START_PROCESS_MOCK = r"""
function Invoke-TestRunAs {
    param($FilePath,$ArgumentList,$Verb,$WindowStyle);
    if ($Verb -ne 'RunAs' -or $WindowStyle -ne 'Normal' -or
        $FilePath -ne [IO.Path]::Combine($env:SystemRoot,'System32\cmd.exe')) { throw 'Unexpected launch request' };
    [IO.File]::AppendAllText($env:LAUNCHER_TEST_TRACE,'RunAs' + [Environment]::NewLine);
    if ($env:LAUNCHER_TEST_MODE -eq 'cancel') {
        throw [InvalidOperationException]::new('wrapped', [ComponentModel.Win32Exception]::new(1223))
    };
    if ($env:LAUNCHER_TEST_MODE -eq 'missing_directory') {
        $ArgumentList=$ArgumentList.Replace($env:AUTO_GAME_TWO_ROOT,$env:LAUNCHER_TEST_MISSING)
    };
    Microsoft.PowerShell.Management\Start-Process -FilePath $FilePath -ArgumentList $ArgumentList
        -WorkingDirectory $env:LAUNCHER_TEST_OTHER -WindowStyle Hidden -Wait
        -RedirectStandardInput $env:LAUNCHER_TEST_INPUT -RedirectStandardOutput $env:LAUNCHER_TEST_OUTPUT
        -RedirectStandardError $env:LAUNCHER_TEST_ERRORS;
};
"""

CONDA_MOCK = r"""
import json
import os
from pathlib import Path
import sys

with Path(os.environ['LAUNCHER_TEST_TRACE']).open('a', encoding='utf-8') as trace:
    trace.write(json.dumps([os.getcwd(), sys.argv[1:]]) + '\n')
if os.environ['LAUNCHER_TEST_MODE'] == 'conda_error':
    print('Mock Conda startup error', file=sys.stderr)
    sys.exit(7)
"""


@unittest.skipUnless(os.name == 'nt', 'requires Windows CMD and PowerShell')
class LauncherCmdTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / '绝区零 & launcher ! (test)'
        self.project.mkdir()
        self.launcher = self.project / SOURCE.name
        (self.project / 'main.py').write_text("raise AssertionError('GUI must not start')", encoding='ascii')
        conda_mock = self.root / 'mock conda.py'
        conda_mock.write_text(CONDA_MOCK, encoding='ascii')

        source = SOURCE.read_text(encoding='ascii')
        self.assertIn(CHECK_ADMIN, source)
        self.assertIn(f'set "AUTO_GAME_TWO_CONDA={CONDA}"', source)
        self.assertIn(f'set "AUTO_GAME_TWO_ARGS={ARGS}"', source)
        self.assertEqual(source.count('Start-Process -FilePath'), 1)
        self.assertIn("$ErrorActionPreference='Stop';", source)
        source = source.replace(CHECK_ADMIN, "$env:LAUNCHER_TEST_ADMIN -eq 'yes'")
        source = source.replace('Start-Process -FilePath', 'Invoke-TestRunAs -FilePath')
        source = source.replace("$ErrorActionPreference='Stop';",
                                "$ErrorActionPreference='Stop'; " + ' '.join(START_PROCESS_MOCK.splitlines()))
        source = source.replace(CONDA, sys.executable).replace(
            f'set "AUTO_GAME_TWO_ARGS={ARGS}"', f'set "AUTO_GAME_TWO_ARGS="{conda_mock}" {ARGS}"')
        self.launcher.write_text(source, encoding='ascii', newline='\r\n')
        self.console_input = self.root / 'console.in'
        self.console_input.write_bytes(b'echo ELEVATED_PROMPT_STILL_OPEN\r\nexit 0\r\n')
        self.trace, self.output, self.errors = (self.root / name for name in ('trace', 'stdout', 'stderr'))

    def launch(self, mode='accept', *, admin=False):
        cmd = Path(os.environ['SystemRoot']) / 'System32/cmd.exe'
        self.trace.touch()
        env = dict(os.environ, LAUNCHER_TEST_ADMIN='yes' if admin else 'no',
                   LAUNCHER_TEST_MODE=mode, LAUNCHER_TEST_TRACE=str(self.trace),
                   LAUNCHER_TEST_OTHER=str(self.root), LAUNCHER_TEST_INPUT=str(self.console_input),
                   LAUNCHER_TEST_OUTPUT=str(self.output), LAUNCHER_TEST_ERRORS=str(self.errors),
                   LAUNCHER_TEST_MISSING=str(self.root / 'missing project'))
        command = f'"{cmd}" /d /v:off /s /c ""{self.launcher}""'
        result = subprocess.run(command, cwd=self.root, env=env, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=20)
        actions = self.trace.read_text(encoding='utf-8').splitlines()
        return result, actions

    def assert_one_conda_call(self, actions):
        self.assertEqual(len(actions), 1)
        cwd, args = json.loads(actions[0])
        self.assertEqual(Path(cwd), self.project)
        self.assertEqual(args, ARGS.split())

    def test_elevated_child_changes_directory_and_runs_verified_command_once(self):
        result, actions = self.launch()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions[0], 'RunAs')
        self.assert_one_conda_call(actions[1:])
        self.assertNotIn(b'ELEVATED_PROMPT_STILL_OPEN', self.output.read_bytes())

    def test_already_admin_runs_directly(self):
        result, actions = self.launch(admin=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_one_conda_call(actions)
        self.assertFalse(self.output.exists())

    def test_cancelled_uac_never_reaches_conda(self):
        result, actions = self.launch('cancel')
        self.assertEqual(result.returncode, 1223, result.stderr)
        self.assertEqual(actions, ['RunAs'])
        self.assertFalse(self.output.exists())

    def test_elevated_conda_error_is_visible_and_keeps_the_prompt(self):
        result, actions = self.launch('conda_error')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions[0], 'RunAs')
        self.assert_one_conda_call(actions[1:])
        self.assertIn(b'Mock Conda startup error', self.errors.read_bytes())
        self.assertIn(b'ERROR: Launcher startup failed.', self.output.read_bytes())
        self.assertIn(b'ELEVATED_PROMPT_STILL_OPEN', self.output.read_bytes())

    def test_invalid_elevated_directory_reports_error_without_running_conda(self):
        result, actions = self.launch('missing_directory')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(actions, ['RunAs'])
        self.assertTrue(self.errors.read_bytes())
        self.assertIn(b'ERROR: Launcher startup failed.', self.output.read_bytes())
        self.assertIn(b'ELEVATED_PROMPT_STILL_OPEN', self.output.read_bytes())
