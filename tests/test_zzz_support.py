"""迁移后的共享配置读取与旧数据安全边界；不启动任何真实服务。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from games import zzz_support as zzz


class SupportTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.python = self.root / 'python.exe'
        self.python.touch()
        self.profile = dict(instances=[dict(idx=1, active=True, active_in_od=True)],
                            enabled=['email'], game_path=str(self.root / 'ZenlessZoneZero.exe'))

    def inspect(self, profile):
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(profile).encode(), b'')) as call:
            result = zzz.read_profile(self.root)
        self.assertEqual(call.call_args.args[0][:2], [sys.executable, '-I'])
        self.assertEqual(call.call_args.kwargs['cwd'], self.root)
        return result

    def test_config_reader_preserves_instance_and_profile_without_http_entry(self):
        self.assertEqual(self.inspect(self.profile), self.profile)
        self.assertFalse((self.root / 'src/zzz_od/backend/entry/server.py').exists())
        for instances in ([], [dict(idx=2, active=True, active_in_od=True)],
                          [dict(idx=1, active='true', active_in_od=True)],
                          self.profile['instances'] * 2):
            with self.subTest(instances=instances), self.assertRaises(zzz.AdapterError):
                self.inspect(dict(self.profile, instances=instances))

    def test_missing_dependency_and_failed_reader_do_not_fall_back(self):
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 1, b'', b"No module named 'yaml'")) as run, self.assertRaisesRegex(zzz.AdapterError, 'PyYAML'):
            zzz.read_profile(self.root)
        run.assert_called_once()
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'')), self.assertRaises(zzz.AdapterError):
            zzz.read_profile(self.root)

    def test_game_path_and_commit_use_read_only_commands(self):
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(self.profile['game_path']).encode(), b'')) as run:
            self.assertEqual(zzz.read_game_path(self.root), self.profile['game_path'])
            script = run.call_args.args[0][-2]
            self.assertIn('config/01/game_account.yml', script)
            self.assertNotIn('backend', script)
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, b'a'*40, b'')) as run:
            self.assertEqual(zzz.upstream_commit(self.root), 'a'*40)
            self.assertEqual(run.call_args.args[0], ['git', '-C', str(self.root), 'rev-parse', 'HEAD'])

    def test_legacy_paths_and_unreleased_or_corrupt_records_still_protect(self):
        legacy = self.root / 'zzz_http'
        self.assertEqual(zzz.cli_lock(legacy), self.root / 'zzz_cli/active.json')
        path = legacy / 'requests/old.json'
        for fields, guarded in (({}, True), ({'protected': True}, True), ({'protected': False}, False)):
            zzz._write(path, dict(request_id='old', **fields))
            before = path.read_bytes()
            self.assertEqual(zzz.legacy_request_guard(legacy), guarded)
            self.assertEqual(zzz.history(legacy)[0]['request_id'], 'old')
            self.assertEqual(path.read_bytes(), before)
        path.write_text('[]', encoding='utf-8')
        with self.assertRaises(zzz.AdapterError):
            zzz.legacy_request_guard(legacy)
        zzz._exclusive(legacy / 'service.lock', {'owner': 'old'})
        self.assertTrue(zzz.legacy_service_guard(legacy))
        with self.assertRaises(FileExistsError):
            zzz._exclusive(legacy / 'service.lock', {'owner': 'new'})
        self.assertEqual(zzz._read(legacy / 'service.lock'), {'owner': 'old'})
        zzz._exclusive(legacy / 'active.json', {'request_id': 'unknown'})
        (legacy / 'service.lock').unlink()  # 仅临时夹具：服务锁消失不等于请求结束。
        self.assertFalse(zzz.legacy_service_guard(legacy))
        self.assertTrue(zzz.legacy_request_guard(legacy))

    def test_unknown_port_and_legacy_worker_remain_visible_without_control(self):
        installation = zzz.Installation(self.root, self.python, self.root / 'legacy')
        for processes, ports in (([], [{'pid': 7}]),
                                 ([dict(pid=8, name='python.exe', path=None, command=None)], []),
                                 ([dict(pid=9, name='python.exe', path='C:/other/python.exe',
                                        command=str(Path(zzz.__file__).with_name('zzz_worker.py')))], [])):
            with self.subTest(processes=processes), patch.object(zzz, 'system_snapshot',
                    return_value=dict(processes=processes, listeners=ports)):
                self.assertTrue(zzz.inspect_occupancy(installation)['occupied'])
        with patch.object(zzz, 'system_snapshot', side_effect=zzz.AdapterError('不可读')), self.assertRaises(zzz.AdapterError):
            zzz.inspect_occupancy(installation)

    def test_external_image_and_command_evidence_are_independent_of_parser(self):
        root = self.root / 'upstream'
        installation = zzz.Installation(root, self.python)
        rows = [dict(pid=i, name='python.exe', path=str(path) if path else None, command=command)
                for i, (path, command) in enumerate([
                    (sys.executable, 'python main.py'), (sys.executable, 'python -m unittest'),
                    (self.root/'other/python.exe', 'python job.py'), (self.python, 'python job.py'),
                    (root/'runtime/python.exe', 'python job.py'), (sys.executable, 'python -m zzz_od'),
                    (sys.executable, None), (None, 'python job.py'),
                    (self.python.with_name('pythonw.exe'), 'pythonw job.py')])]
        rows[-1]['name'] = 'pythonw.exe'
        self.python.unlink()  # 残留映像仍须核对。
        self.assertEqual(zzz.other_workers(rows, installation), rows[3:])
        with self.assertRaisesRegex(zzz.AdapterError, '盒子环境'):
            zzz.other_workers(rows, zzz.Installation(root, sys.executable))

    def test_new_root_requires_saved_external_image_or_explicit_binding(self):
        root = self.root / 'upstream'
        env = root / 'config/env.yml'
        env.parent.mkdir(parents=True)
        installation = zzz.Installation(root, None)
        for content in (None, 'python_path: relative/python.exe', 'python_path: [', '[]',
                        'python_path: ' + (self.root/'missing/python.exe').as_posix()):
            if content is not None:
                env.write_text(content, encoding='utf-8')
            with self.subTest(content=content), self.assertRaises(zzz.AdapterError):
                installation.worker_image()
        env.write_text('python_path: ' + self.python.as_posix(), encoding='utf-8')
        self.assertEqual(installation.worker_image(), self.python)

    def test_query_failure_is_not_an_empty_process_list(self):
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, b'', b'')), self.assertRaises(zzz.AdapterError):
            zzz.system_snapshot(parent_pid=42)
        data = json.dumps(dict(processes=[], listeners=[])).encode()
        with patch.object(zzz.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, data, b'')) as run:
            self.assertEqual(zzz.system_snapshot(parent_pid=42), dict(processes=[], listeners=[]))
            script = run.call_args.args[0][-1]
            self.assertIn('ParentProcessId=42', script)
            self.assertIn('LocalPort -eq 23001', script)


if __name__ == '__main__':
    unittest.main()
