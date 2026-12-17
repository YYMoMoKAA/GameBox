"""离线协议测试：所有 subprocess 调用均被替换，绝不操作真实游戏。"""

from datetime import datetime
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from games import starrail as sr


ID = "20261104-120000-ab12"
OTHER_ID = "20261104-120001-cd34"


class StarrailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cli = self.root / "m7a.exe"
        for name in ["m7a.exe", "March7th Assistant.exe", "config.yaml",
                     "assets/config/version.txt"]:
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture", encoding="utf-8")
        patcher = patch("games.starrail.subprocess.run")
        self.process = patcher.start()
        self.addCleanup(patcher.stop)
        self.process.side_effect = AssertionError("未配置的调用禁止执行")
        patcher = patch("games.starrail.subprocess.Popen")
        self.popen = patcher.start()
        self.addCleanup(patcher.stop)
        self.popen.side_effect = AssertionError("未配置的调用禁止执行")

    def output(self, data, code=0, prefix="", stderr=b""):
        self.process.side_effect = None
        text = prefix + json.dumps(data, ensure_ascii=True)
        self.process.return_value = subprocess.CompletedProcess([], code, text.encode(), stderr)

    def record(self, state="success", code=0, **extra):
        data = dict(schema=1, run_id=ID, status=state, exit_code=code,
                    ended_at="2026-11-04T12:01:00+08:00", error=None)
        data.update(extra)
        return data

    def write_record(self, text):
        file = self.root / "logs/runs" / f"{ID}.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def test_invalid_cli_and_missing_files(self):
        with self.assertRaises(ValueError):
            sr.validate_cli(self.root / "March7th Assistant.exe")
        self.cli.unlink()
        with self.assertRaises(FileNotFoundError):
            sr.query_status(self.cli)
        self.process.assert_not_called()

    def test_missing_config_and_worker(self):
        (self.root / "March7th Assistant.exe").unlink()
        with self.assertRaises(FileNotFoundError):
            sr.build_start_command(self.cli, "daily")
        (self.root / "config.yaml").unlink()
        with self.assertRaises(FileNotFoundError):
            sr.validate_cli(self.cli)

    def test_migrated_config_controls_start_and_never_uses_stale_root_copy(self):
        folder = self.root / 'userdata'
        folder.mkdir()
        self.assertEqual(sr.config_path(self.cli), folder / 'config.yaml')
        with self.assertRaises(FileNotFoundError):
            sr.build_start_command(self.cli, 'routine')
        (folder / 'config.yaml').touch()
        self.assertEqual(sr.build_start_command(self.cli, 'routine')[0], str(self.cli))

    def test_query_status_and_cwd(self):
        self.output(dict(schema=1, active_run=None, recent_runs=[]))
        result = sr.query_status(self.cli)
        self.assertTrue(result.ok)
        args, kwargs = self.process.call_args
        self.assertEqual(args[0], [str(self.cli.resolve()), "--status"])
        self.assertEqual(kwargs["cwd"], self.root)
        self.assertFalse(kwargs["shell"])

    def test_query_failure_preserves_payload_and_stderr(self):
        self.output({"error": "permission denied"}, 1, stderr=b"registry failure")
        result = sr.query_status(self.cli)
        self.assertFalse(result.ok)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.data["error"], "permission denied")
        self.assertEqual(result.stderr, "registry failure")

    def test_task_list_and_wrong_shapes(self):
        self.output([{"id": "daily", "name": "每日实训"}], prefix="[m7a] note\n")
        self.assertTrue(sr.list_tasks(self.cli).ok)
        for data in [{}, [1], [{"id": "--status", "name": "bad"}]]:
            with self.subTest(data=data):
                self.output(data)
                self.assertFalse(sr.list_tasks(self.cli).ok)
        self.output([])
        self.assertFalse(sr.query_status(self.cli).ok)

    def test_mixed_and_pretty_json(self):
        data = {"run_id": ID, "nested": {"status": "running"}}
        text = '[m7a] starting\n' + json.dumps(data, indent=2) + '\nfinished\n'
        self.assertEqual(sr.parse_json_output(text), data)
        self.assertEqual(sr.parse_json_output('\ufeff  ' + json.dumps(data)), data)
        self.assertEqual(sr.parse_json_output('{}\nnotice\n[1, 2]\n'), [1, 2])
        for text in ['plain output', '{"broken":\n  {"status":"success"}\n']:
            with self.assertRaises(ValueError):
                sr.parse_json_output(text)

    def test_invalid_json_output_is_command_failure(self):
        self.process.side_effect = None
        self.process.return_value = subprocess.CompletedProcess([], 0, b"not json", b"")
        result = sr.query_status(self.cli)
        self.assertFalse(result.ok)
        self.assertEqual(result.stdout, "not json")

    def test_timeout_and_os_error(self):
        self.process.side_effect = subprocess.TimeoutExpired("m7a", 1, output=b"partial")
        result = sr.query_status(self.cli, timeout=1)
        self.assertFalse(result.ok)
        self.assertIsNone(result.returncode)
        self.assertEqual(result.stdout, "partial")
        self.process.side_effect = PermissionError("denied")
        self.assertIn("denied", sr.query_status(self.cli).error)

    def test_start_command_is_explicit_without_execution(self):
        command = sr.build_start_command(self.cli, "routine")
        self.assertEqual(command[1:], ["routine", "--after-finish", "None",
                                     "--non-interactive", "--detach", "--json"])
        self.process.assert_not_called()
        for task in ["", "--help", "daily --force", "../main", None]:
            with self.subTest(task=task), self.assertRaises(ValueError):
                sr.build_start_command(self.cli, task)

    def test_detach_ack_is_not_task_completion(self):
        self.output({"run_id": ID, "status": "running", "pid": 123}, prefix="[m7a] UAC\n")
        result = sr.start_task(self.cli, "routine")
        self.assertTrue(result.ok)
        self.assertEqual(sr.extract_run_id(result.data), ID)
        self.assertEqual(sr.map_run_record(result.data, ID).state, "unknown")
        self.popen.assert_not_called()

    def test_admin_starts_worker_without_waiting_or_elevating_again(self):
        self.popen.side_effect = None
        result = sr.start_task(self.cli, "routine", already_admin=True)
        run_id = sr.extract_run_id(result.data)
        self.popen.assert_called_once_with(
            [str(self.root / "March7th Assistant.exe"), "routine", "--after-finish", "None",
             "--non-interactive", "--run-id", run_id],
            cwd=self.root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.process.assert_not_called()
        self.assertIs(result.process, self.popen.return_value)
        self.assertEqual(result.process.mock_calls, [])
        self.assertIsNone(result.returncode)
        self.assertFalse(result.ok)
        self.assertEqual(sr.read_run_record(self.cli, run_id).state, "unknown")

    def test_admin_run_id_collision_leaves_old_record_in_place(self):
        self.write_record(json.dumps(self.record()))
        with patch("games.starrail.datetime") as clock, patch("games.starrail.secrets.token_hex", return_value="ab12"):
            clock.now.return_value = datetime(2026, 11, 4, 12)
            with self.assertRaisesRegex(ValueError, "run ID 已存在"):
                sr.start_task(self.cli, "routine", already_admin=True)
        self.popen.assert_not_called()
        self.process.assert_not_called()
        self.assertEqual(sr.read_run_record(self.cli, ID).state, "upstream_success")

    def test_admin_process_creation_failure_does_not_retry_with_uac(self):
        self.popen.side_effect = PermissionError("权限不足")
        with self.assertRaisesRegex(PermissionError, "权限不足"):
            sr.start_task(self.cli, "routine", already_admin=True)
        self.popen.assert_called_once()
        self.process.assert_not_called()

    def test_run_id_validation_and_matching(self):
        for value in ["latest", "current", "../x", "20261104-120000-AB12", ID + "\n", None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                sr.extract_run_id({"run_id": value})
        with self.assertRaises(ValueError):
            sr.extract_run_id({"run_id": OTHER_ID}, expected=ID)
        self.output({"status": "running"})
        self.assertFalse(sr.start_task(self.cli, "daily").ok)

    def test_migrated_runs_feed_history_worker_checks_and_exact_legacy_reads(self):
        from ui import data
        self.write_record(json.dumps(self.record()))
        current = self.root / 'userdata/logs/runs'
        current.mkdir(parents=True)
        (self.root/'userdata/config.yaml').touch()
        (current / f'{OTHER_ID}.json').write_text(json.dumps(self.record(
            run_id=OTHER_ID, pid=123, pid_create_time=1, lock='acquired')), encoding='utf-8')
        (current / f'{OTHER_ID}.log').write_text('mock routine\n', encoding='utf-8')
        with patch.object(data, 'ARCHIVE_ROOT', self.root/'archive'), patch.object(
                data, 'worker_state', return_value='exited'):
            self.assertEqual(sr.read_run_record(self.cli, ID).state, 'upstream_success')
            rows = {r['run_id']: r for r in data.read_history(self.cli)}
            self.assertEqual(set(rows), {ID, OTHER_ID})
            self.assertEqual(Path(rows[OTHER_ID]['log_path']).parent, current)
            self.assertFalse(data.has_active_worker(self.cli))
            (current/'active.json').touch()
            self.assertTrue(data.has_active_worker(self.cli))
            (current/'active.json').unlink()
            with patch.object(data, 'worker_state', return_value='alive'):
                self.assertTrue(data.has_active_worker(self.cli))

    def test_missing_corrupt_and_mismatched_records(self):
        self.assertEqual(sr.read_run_record(self.cli, ID).state, "unknown")
        self.write_record('{bad')
        result = sr.read_run_record(self.cli, ID)
        self.assertEqual(result.state, "unknown")
        self.assertEqual(result.raw, '{bad')
        self.write_record(json.dumps(self.record(run_id=OTHER_ID)))
        self.assertEqual(sr.read_run_record(self.cli, ID).state, "unknown")

    def test_confirmed_state_mapping(self):
        for state, code in [("success", 0), ("failed", 1), ("blocked", 4),
                            ("stopped", 6), ("interrupted", 1), ("aborted", 1)]:
            with self.subTest(state=state):
                result = sr.map_run_record(self.record(state, code), ID)
                self.assertEqual(result.state, sr.STATES[state])
                self.assertTrue(result.terminal)
                self.assertIsNone(result.game_completed)
        result = sr.map_run_record(self.record("running", None, ended_at=None), ID)
        self.assertEqual(result.state, "running")
        self.assertFalse(result.terminal)

    def test_incomplete_or_conflicting_terminal_stays_unknown(self):
        for changes in [dict(status="future_status"), dict(schema=2), dict(ended_at=None),
                        dict(ended_at="invalid"), dict(exit_code=None), dict(exit_code=1),
                        dict(status=[]), dict(exit_code=True), dict(error="conflicting error")]:
            with self.subTest(changes=changes):
                result = sr.map_run_record(self.record(**changes), ID)
                self.assertEqual(result.state, "unknown")
                self.assertFalse(result.terminal)
        self.write_record(json.dumps(self.record()))
        self.assertEqual(sr.read_run_record(self.cli, ID).state, "upstream_success")
        failed = sr.map_run_record(self.record("failed", 1, error="navigation failed"), ID)
        self.assertEqual(failed.error, "navigation failed")
        self.assertEqual(failed.raw["error"], "navigation failed")

    def test_stop_ack_does_not_prove_stopped(self):
        ack = dict(run_id=ID, action="stop", acknowledged=True,
                   state="stopping", status="running")
        self.output(ack)
        result = sr.request_control(self.cli, ID)
        self.assertTrue(result.ok)
        self.assertEqual(result.data["state"], "stopping")
        self.assertEqual(sr.map_run_record(result.data, ID).state, "unknown")
        self.assertEqual(sr.read_run_record(self.cli, ID).state, "unknown")
        command = self.process.call_args.args[0]
        self.assertEqual(command[1:], ["--control", ID, "stop", "--json"])

    def test_control_rejects_aliases_wrong_id_and_bad_actions(self):
        for value in ["latest", "current"]:
            with self.assertRaises(ValueError):
                sr.request_control(self.cli, value)
        with self.assertRaises(ValueError):
            sr.request_control(self.cli, ID, "kill")
        for changes in [dict(run_id=OTHER_ID), dict(action="pause"), dict(acknowledged="yes")]:
            data = dict(run_id=ID, action="stop", acknowledged=True)
            data.update(changes)
            self.output(data)
            self.assertFalse(sr.request_control(self.cli, ID).ok)


if __name__ == "__main__":
    unittest.main()
