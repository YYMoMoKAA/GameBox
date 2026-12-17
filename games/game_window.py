"""按调用方提供的进程身份请求普通窗口关闭，等待同一进程退出。"""
import json
from pathlib import Path
import subprocess


# 输入经 stdin 传 JSON。保留 Process.Handle，避免等待期间改用复用后的 PID。
SCRIPT = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
try {
    $r=[Console]::In.ReadToEnd() | ConvertFrom-Json
    $queryErrors=@()
    $games=@(Get-Process -Name $r.name -ErrorAction SilentlyContinue -ErrorVariable queryErrors)
    if (@($queryErrors | Where-Object { $_.CategoryInfo.Category -ne 'ObjectNotFound' }).Count -gt 0) { throw '无法可靠查询游戏进程' }
    if ($games.Count -eq 0) { @{status='absent';reason='游戏进程已不存在'} | ConvertTo-Json -Compress; exit }
    if ($games.Count -ne 1) { throw '存在多个同名进程，无法确认游戏目标' }
    $p=$games[0]
    if ($r.bound_window) {
        $identity="PID=$($p.Id)，HWND=$($r.bound_window)，预期路径=$($r.path)"
        try {
            $held=$p.Handle
            Add-Type -Namespace AutoGame -Name ProcessImage -MemberDefinition @'
[DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
private static extern bool QueryFullProcessImageName(IntPtr process, uint flags, System.Text.StringBuilder name, ref uint size);
public static string Read(IntPtr process) {
    uint size = 32768;
    var name = new System.Text.StringBuilder((int)size);
    if (!QueryFullProcessImageName(process, 0, name, ref size))
        throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
    return name.ToString();
}
'@
            $path=[AutoGame.ProcessImage]::Read($held)
        } catch { throw "无法读取游戏映像路径（$identity）：$($_.Exception.GetBaseException().Message)" }
        if (-not [string]::Equals($path,$r.path,[StringComparison]::OrdinalIgnoreCase)) {
            throw "游戏进程路径不匹配（$identity，实际路径=$path）"
        }
    } else {
        $held=$p.Handle
        $path=$p.Path
        if (-not $path -or -not [string]::Equals($path,$r.path,[StringComparison]::OrdinalIgnoreCase)) { throw '游戏进程路径不匹配或不可读' }
    }
    $stamp=$p.StartTime.ToUniversalTime().Ticks.ToString()
    if ($r.action -eq 'capture' -and -not $r.bound_window) {
        @{status='captured';path=$path;pid=$p.Id;created=$stamp} | ConvertTo-Json -Compress
        exit
    }
    if ($r.action -eq 'close' -and ($p.Id -ne $r.pid -or $stamp -ne $r.created)) { throw '游戏进程身份变化，禁止关闭' }
    if ($r.bound_window -or $r.verify_window -or $r.verify_dispatch) {
        Add-Type -Namespace AutoGame -Name WindowOwner -MemberDefinition @'
[DllImport("user32.dll")]
public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
[DllImport("user32.dll")]
public static extern IntPtr GetAncestor(IntPtr window, uint flags);
[DllImport("user32.dll")]
public static extern bool IsWindowEnabled(IntPtr window);
[DllImport("user32.dll", ExactSpelling = true, SetLastError = true)]
private static extern bool PostMessageW(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
public static void RequestClose(IntPtr window) {
    if (!IsWindowEnabled(window)) throw new InvalidOperationException("Game window is disabled");
    if (!PostMessageW(window, 0x0010, IntPtr.Zero, IntPtr.Zero))
        throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
}
'@
        $p.Refresh()
        $window=if ($r.bound_window) { [IntPtr][long]$r.bound_window } else { $p.MainWindowHandle }
        [uint32]$owner=0
        if ($window -eq [IntPtr]::Zero -or
            [AutoGame.WindowOwner]::GetWindowThreadProcessId($window,[ref]$owner) -eq 0 -or $owner -ne $p.Id) {
            throw '无法确认游戏主窗口归属'
        }
        if ($r.bound_window -and [AutoGame.WindowOwner]::GetAncestor($window, 2) -ne $window) {
            throw 'MaaEnd 记录的窗口不是游戏顶层窗口'
        }
    }
    if ($r.action -eq 'capture') {
        @{status='captured';path=$path;pid=$p.Id;created=$stamp;window=$window.ToInt64()} | ConvertTo-Json -Compress
        exit
    }
    if ($r.action -ne 'close') { throw '无法识别游戏窗口操作' }
    if ($p.HasExited) { @{status='absent';reason='原游戏进程已退出'} | ConvertTo-Json -Compress; exit }
    if ($r.bound_window -or $r.verify_dispatch) {
        [AutoGame.WindowOwner]::RequestClose($window)
    } elseif (-not $p.CloseMainWindow()) { throw '未找到可正常关闭的主窗口，或关闭请求被系统拒绝' }
    $waitMs=if ($r.exit_timeout_ms) { [int]$r.exit_timeout_ms } else { 10000 }
    if ($r.record_wait) {
        $dispatched=[DateTimeOffset]::Now.ToString('o')
        $timer=[Diagnostics.Stopwatch]::StartNew()
    }
    $exited=$p.WaitForExit($waitMs)
    if ($r.record_wait) { $timer.Stop() }
    if ($exited) {
        $reply=@{status='closed';reason='普通窗口关闭后已确认原游戏进程退出'}
    } else {
        $reason=if ($r.exit_timeout_ms) { '已发送普通关闭请求，等待原进程退出超时（' + ($waitMs/1000) + '秒）' } else { '普通关闭后等待退出超时' }
        $reply=@{status='unknown';reason=$reason}
        if ($r.verify_dispatch) { $reply.close_timed_out=$true }
    }
    if ($r.record_wait) {
        $reply.dispatched_at=$dispatched
        $reply.wait_limit_ms=$waitMs
        $reply.wait_elapsed_ms=$timer.ElapsedMilliseconds
        $reply.wait_result=if ($exited) { 'exited' } else { 'timeout' }
    }
    $reply | ConvertTo-Json -Compress
} catch { @{status='blocked';reason=$_.Exception.Message} | ConvertTo-Json -Compress }
'''


def _powershell(request):
    try:
        reply = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', SCRIPT],
            input=json.dumps(request).encode('utf-8'), capture_output=True,
            timeout=max(25, request.get('exit_timeout_ms', 10000)/1000 + 15),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('查询或等待游戏退出超时') from exc
    if reply.returncode:
        raise RuntimeError('游戏进程检查/普通关闭失败')
    data = json.loads(reply.stdout.decode('utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('游戏关闭响应格式不明')
    return data


def _has_identity(data, path):
    return (type(data.get('pid')) is int and data['pid'] > 0
            and str(data.get('created', '')).isdigit()
            and str(data.get('path', '')).lower() == str(path).lower())


def check_target(path, executable, *, target=None, verify_window=False, exit_timeout=10, verify_dispatch=False,
                 bound_window=None, record_wait=False):
    path = Path(path).resolve()
    if path.name.lower() != executable.lower() or not path.is_file():
        raise ValueError(f'仅支持已确认路径的本地 {executable}')
    request = dict(action='capture', path=str(path), name=path.stem)
    if target is not None:
        if not _has_identity(target, path):
            raise ValueError('游戏身份快照无效')
        request.update(action='close', pid=target['pid'], created=target['created'], verify_window=verify_window)
        if exit_timeout != 10:
            request['exit_timeout_ms'] = exit_timeout * 1000
        if record_wait:
            request['record_wait'] = True
        if verify_dispatch:
            request['verify_dispatch'] = True
    if bound_window is not None:
        if type(bound_window) is not int or not 0 < bound_window < 2**63:
            raise ValueError('游戏窗口句柄无效')
        if target is not None and target.get('window') != bound_window:
            raise ValueError('收尾时无法确认原窗口仍对应已核实的游戏进程')
        request['bound_window'] = bound_window
    result = _powershell(request)
    if target is None and result.get('status') == 'captured':
        if not _has_identity(result, path) or (bound_window is not None and result.get('window') != bound_window):
            raise ValueError('无法核实游戏身份')
        return dict(result, path=str(path))
    return result
