@echo off
setlocal DisableDelayedExpansion
set "ERRORLEVEL="
set "AUTO_GAME_TWO_ROOT=%~dp0"
set "AUTO_GAME_TWO_CONDA=%CONDA_EXE%"
if not defined AUTO_GAME_TWO_CONDA for %%I in (conda.exe) do set "AUTO_GAME_TWO_CONDA=%%~$PATH:I"
if not exist "%AUTO_GAME_TWO_CONDA%" (
    echo Set CONDA_EXE to the full path to conda.exe.
    pause
    exit /b 1
)
set "AUTO_GAME_TWO_ARGS=run --no-capture-output -n auto-game-two python main.py"

rem Run the verified command in a visible admin CMD, with its own explicit directory change.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -Command ^
    "$ErrorActionPreference='Stop';" ^
    "$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent());" ^
    "if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 0 };" ^
    "$directory=$env:AUTO_GAME_TWO_ROOT; if ($directory.Contains([char]37)) { throw 'The launcher directory cannot contain a percent sign.' };" ^
    "$q=[string][char]34; $command='cd /d ' + $q + $directory + $q + ' && ' + $q + $env:AUTO_GAME_TWO_CONDA + $q + ' ' + $env:AUTO_GAME_TWO_ARGS;" ^
    "$argsLine='/d /v:off /s /k ' + $q + $command + ' && exit || echo ERROR: Launcher startup failed. See the output above.' + $q;" ^
    "try { Start-Process -FilePath ([IO.Path]::Combine($env:SystemRoot,'System32\cmd.exe')) -ArgumentList $argsLine -Verb RunAs -WindowStyle Normal; exit 10 }" ^
    "catch { for ($e=$_.Exception; $null -ne $e; $e=$e.InnerException) { if ($e -is [ComponentModel.Win32Exception] -and $e.NativeErrorCode -eq 1223) { exit 1223 } }; [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
set "elevation_exit=%errorlevel%"
if "%elevation_exit%"=="10" exit /b 0
if "%elevation_exit%"=="1223" exit /b 1223
if not "%elevation_exit%"=="0" goto elevation_error

pushd "%AUTO_GAME_TWO_ROOT%"
if errorlevel 1 goto directory_error

if not exist "%AUTO_GAME_TWO_CONDA%" (
    echo ERROR: Conda was not found at "%AUTO_GAME_TWO_CONDA%".
    goto failed
)
if not exist "main.py" (
    echo ERROR: main.py was not found in the launcher directory.
    goto failed
)

"%AUTO_GAME_TWO_CONDA%" %AUTO_GAME_TWO_ARGS%
set "launcher_exit=%errorlevel%"
if not "%launcher_exit%"=="0" (
    echo ERROR: Launcher exited with code %launcher_exit%. See the output above.
    pause
)
popd
exit /b %launcher_exit%

:failed
pause
popd
exit /b 1

:directory_error
echo ERROR: Cannot use the launcher directory as the working directory.
pause
exit /b 1

:elevation_error
echo ERROR: Could not start the launcher with administrator privileges.
pause
exit /b 1
