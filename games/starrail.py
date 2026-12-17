"""三月七 CLI 边界，仅使用标准库。

调用方必须显式调用 start_task/request_control 才会运行或控制任务。
命令完成、启动回执、停止回执均不等于游戏目标完成。
协议依据：上游 main.py、utils/cli_entry.py、utils/runs.py。
"""

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import secrets
import subprocess
from typing import Any


RUN_ID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")
TASK_ID = re.compile(r"[a-z][a-z0-9_]*")
STATES = {
    "running": "running",
    "success": "upstream_success",
    "failed": "failed",
    "blocked": "blocked",
    "stopped": "stopped",
    "interrupted": "interrupted",
    "aborted": "aborted",
    "not_started": "not_started",
}


@dataclass
class CommandResult:
    command: tuple[str, ...]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    data: Any = None
    error: str | None = None
    process: subprocess.Popen | None = None

    @property
    def ok(self) -> bool:
        """仅表示命令及协议解析成功，不表示任务成功。"""
        return self.returncode == 0 and self.error is None


@dataclass
class RunResult:
    run_id: str
    state: str = "unknown"
    raw: Any = None
    error: str | None = None
    # 本模块没有游戏内验收证据，永不自动置为 True。
    game_completed: bool | None = None

    @property
    def terminal(self) -> bool:
        return self.state not in ("unknown", "running")


def config_path(cli: Path) -> Path:
    # After migration the userdata directory is authoritative, even if its file is missing.
    folder = cli.parent / "userdata"
    return (folder if folder.exists() else cli.parent) / "config.yaml"


def validate_cli(cli_path: str | Path, *, require_worker: bool = False, require_config: bool = True) -> Path:
    """检查非提权入口和必要文件，不执行程序或修改安装目录。"""
    cli = Path(cli_path).resolve()
    if cli.name.lower() != "m7a.exe":
        raise ValueError("必须指定非提权入口 m7a.exe")
    required = [cli, cli.parent / "assets/config/version.txt"]
    if require_config:
        required.append(config_path(cli))
    if require_worker:
        required.append(cli.parent / "March7th Assistant.exe")
    for path in required:
        if not path.is_file():
            raise FileNotFoundError(f"必要文件不存在：{path}")
    return cli


def run_directories(root: Path) -> tuple[Path, Path]:
    return root / "userdata/logs/runs", root / "logs/runs"


def run_directory(root: Path, run_id: str) -> Path:
    migrated, legacy = run_directories(root)
    # A migrated record takes precedence. Read an exact legacy ID if it was left behind.
    if (legacy / f"{run_id}.json").exists() and not (migrated / f"{run_id}.json").exists():
        return legacy
    return migrated if migrated.parent.exists() else legacy


def active_markers(root: Path) -> tuple[Path, ...]:
    return tuple(folder / "active.json" for folder in run_directories(root))


def parse_json_output(stdout: str) -> Any:
    """读取提示文本间的最后一个完整 JSON 对象/数组，不误取内部嵌套对象。"""
    text = stdout.lstrip("\ufeff \t\r\n")
    decoder = json.JSONDecoder()
    position = 0
    found = False
    value = None
    while position < len(text):
        if text[position] in "{[":
            try:
                candidate, end = decoder.raw_decode(text, position)
            except ValueError:
                pass
            else:
                if isinstance(candidate, (dict, list)):
                    value, found = candidate, True
                    position = end
        newline = text.find("\n", position)
        if newline == -1:
            break
        position = newline + 1
    if not found:
        raise ValueError("stdout 中没有完整的 JSON 对象或数组")
    return value


def _text(output: bytes | str | None) -> str:
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output or ""


def _execute(command: list[str], timeout: float) -> CommandResult:
    result = CommandResult(tuple(command), None)
    try:
        process = subprocess.run(
            command, cwd=Path(command[0]).parent, capture_output=True,
            timeout=timeout, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        result.stdout, result.stderr = _text(exc.stdout), _text(exc.stderr)
        result.error = "CLI 等待超时；不能推断管理员 worker 是否已启动或停止"
        return result
    except OSError as exc:
        result.error = str(exc)
        return result
    result.returncode = process.returncode
    result.stdout, result.stderr = _text(process.stdout), _text(process.stderr)
    try:
        result.data = parse_json_output(result.stdout)
    except ValueError as exc:
        result.error = str(exc)
    if process.returncode != 0:
        result.error = f"CLI 退出码 {process.returncode}" + (
            f"；{result.error}" if result.error else "")
    return result


def query_status(cli_path: str | Path, *, timeout: float = 30) -> CommandResult:
    """允许上游诊断日志和临时探测；不执行任务。"""
    result = _execute([str(validate_cli(cli_path, require_config=False)), "--status"], timeout)
    if result.ok and (not isinstance(result.data, dict)
                      or result.data.get("schema") != 1
                      or "active_run" not in result.data
                      or not isinstance(result.data.get("recent_runs"), list)):
        result.error = "不支持的 status JSON 格式"
    return result


def list_tasks(cli_path: str | Path, *, timeout: float = 30) -> CommandResult:
    """查询任务表；上游可能追加配置诊断日志。"""
    result = _execute([str(validate_cli(cli_path)), "--list", "--json"], timeout)
    if result.ok and (not isinstance(result.data, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("id"), str)
        or not TASK_ID.fullmatch(row["id"]) or not isinstance(row.get("name"), str)
        for row in result.data
    )):
        result.error = "不支持的任务列表 JSON 格式"
    return result


def build_start_command(cli_path: str | Path, task_id: str, *, run_id: str | None = None) -> list[str]:
    """只构造命令；task_id 应来自 list_tasks，不允许无参数默认运行或附加选项。"""
    cli = validate_cli(cli_path, require_worker=True)
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("必须提供明确的任务 ID")
    args = [task_id, "--after-finish", "None", "--non-interactive"]
    if run_id is None:
        return [str(cli), *args, "--detach", "--json"]
    _check_run_id(run_id)
    return [str(cli.with_name("March7th Assistant.exe")), *args, "--run-id", run_id]


def _check_run_id(run_id: str) -> None:
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError("必须使用确切 run ID，不接受 latest/current 或路径")


def extract_run_id(data: Any, *, expected: str | None = None) -> str:
    if not isinstance(data, dict):
        raise ValueError("回执不是 JSON 对象")
    run_id = data.get("run_id")
    _check_run_id(run_id)
    if expected is not None:
        _check_run_id(expected)
        if run_id != expected:
            raise ValueError("run ID 不匹配")
    return run_id


def start_task(cli_path: str | Path, task_id: str, *, already_admin: bool = False,
               timeout: float = 120) -> CommandResult:
    """有副作用：启动任务。启动回执和进程句柄均不代表任务终态。

    普通权限由上游转交；已提权时直接创建 worker，不等待日常结束。
    """
    if already_admin:
        # 上游在管理员分支忽略 --detach。按上游 worker 协议预先分配编号。
        run_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        command = build_start_command(cli_path, task_id, run_id=run_id)
        root = Path(command[0]).parent
        if any((runs / (run_id + suffix)).exists()
               for runs in run_directories(root)
               for suffix in (".json", ".log", ".control", ".control.state")):
            raise ValueError("本次 run ID 已存在，未启动管理员 worker")
        process = subprocess.Popen(
            command, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return CommandResult(tuple(command), None, data={"run_id": run_id}, process=process)

    result = _execute(build_start_command(cli_path, task_id), timeout)
    if result.ok:
        try:
            extract_run_id(result.data)
        except ValueError as exc:
            result.error = str(exc)
    return result


def read_run_record(cli_path: str | Path, run_id: str) -> RunResult:
    """只读确切 ID 的记录；不扫描最新记录，不根据 PID 猜测进程存活。"""
    _check_run_id(run_id)
    root = validate_cli(cli_path).parent
    runs = run_directory(root, run_id).resolve()
    path = (runs / f"{run_id}.json").resolve()
    if not path.is_relative_to(root) or not path.is_relative_to(runs):
        return RunResult(run_id, error="记录路径超出安装目录")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        return RunResult(run_id, error=f"记录不可读：{exc}")
    try:
        record = json.loads(text)
    except ValueError as exc:
        return RunResult(run_id, raw=text, error=f"记录 JSON 损坏：{exc}")
    return map_run_record(record, run_id)


def map_run_record(record: Any, run_id: str) -> RunResult:
    """仅完整、匹配的上游记录可报告 upstream_success，仍不确认游戏目标。"""
    _check_run_id(run_id)
    result = RunResult(run_id, raw=record)
    try:
        extract_run_id(record, expected=run_id)
        if record.get("schema") != 1:
            raise ValueError("不支持的运行记录 schema")
        state = STATES.get(record.get("status"), "unknown")
        if state == "unknown":
            raise ValueError("未知上游状态")
        if state == "running":
            result.state = state
            return result  # 只反映记录，不保证 worker 此刻仍存活。
        ended = record.get("ended_at")
        code = record.get("exit_code")
        if not isinstance(ended, str) or not ended or type(code) is not int:
            raise ValueError("终态记录缺少结束时间或退出码")
        datetime.fromisoformat(ended)
        if (state == "upstream_success" and code != 0) or (
            state == "stopped" and code != 6
        ) or (state != "upstream_success" and code == 0):
            raise ValueError("上游状态与退出码冲突")
        if state == "upstream_success" and record.get("error"):
            raise ValueError("成功记录同时包含错误，结果待核实")
        result.state = state
        result.error = record.get("error") or record.get("reason")
    except (ValueError, TypeError) as exc:
        result.error = str(exc)
    return result


def request_control(cli_path: str | Path, run_id: str, action: str = "stop",
                    *, timeout: float = 30) -> CommandResult:
    """有副作用：发送确切 ID 的控制请求。回执不能用作任务终态记录。"""
    _check_run_id(run_id)
    if action not in ("pause", "resume", "stop"):
        raise ValueError("控制操作只能是 pause/resume/stop")
    cli = validate_cli(cli_path)
    result = _execute([str(cli), "--control", run_id, action, "--json"], timeout)
    if result.ok:
        try:
            extract_run_id(result.data, expected=run_id)
            if result.data.get("action") != action or type(result.data.get("acknowledged")) is not bool:
                raise ValueError("无效控制回执")
        except ValueError as exc:
            result.error = str(exc)
    return result
