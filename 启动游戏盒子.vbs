Option Explicit

Dim files, shell, root, windows, conda, logDir, logPath, command, exitCode
Set files = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = files.GetParentFolderName(WScript.ScriptFullName)
windows = shell.ExpandEnvironmentStrings("%SystemRoot%") & "\System32\"

If WScript.Arguments.Count = 0 Then
    ' Keep the normal launch elevated, without starting a visible CMD for UAC.
    Dim desktop
    Set desktop = CreateObject("Shell.Application")
    On Error Resume Next
    desktop.ShellExecute windows & "wscript.exe", Quote(WScript.ScriptFullName) & " --elevated", root, "runas", 1
    If Err.Number <> 0 Then Fail "Could not request administrator privileges. " & Err.Description
    WScript.Quit
End If
If WScript.Arguments.Count <> 1 Then Fail "Invalid launcher arguments."
If WScript.Arguments(0) <> "--elevated" Then Fail "Invalid launcher arguments."

conda = shell.Environment("Process")("CONDA_EXE")
If conda = "" Then
    Dim folder
    For Each folder In Split(shell.Environment("Process")("PATH"), ";")
        If folder <> "" Then
            If files.FileExists(folder & "\conda.exe") Then
                conda = folder & "\conda.exe"
                Exit For
            End If
        End If
    Next
End If
If Not files.FileExists(conda) Then Fail "Conda was not found at " & conda
If Not files.FileExists(root & "\main.py") Then Fail "main.py was not found in " & root
If InStr(root, "%") > 0 Then Fail "The launcher directory cannot contain a percent sign."

logDir = root & "\.local"
logPath = logDir & "\launcher-startup.log"
On Error Resume Next
If Not files.FolderExists(logDir) Then files.CreateFolder logDir
If Err.Number <> 0 And Not files.FolderExists(logDir) Then Fail "Could not create the log directory. " & Err.Description
Err.Clear
shell.CurrentDirectory = root
If Err.Number <> 0 Then Fail "Could not set the launcher working directory. " & Err.Description

' The hidden CMD keeps Conda activation and redirects both streams to the local log.
command = Quote(windows & "cmd.exe") & " /d /v:off /s /c " & Quote( _
    Quote(conda) & " run --no-capture-output -n auto-game-two python main.py >> " & Quote(logPath) & " 2>&1")
exitCode = shell.Run(command, 0, True)
If Err.Number <> 0 Then Fail "Could not start the launcher. " & Err.Description
If exitCode <> 0 Then Fail "The launcher exited with code " & exitCode & "." & vbCrLf & _
    "Log: " & logPath & vbCrLf & "Run the console launcher to see the output directly."

Function Quote(value)
    Quote = Chr(34) & value & Chr(34)
End Function

Sub Fail(message)
    shell.Popup message, 0, "Game Box - Startup error", 16
    WScript.Quit 1
End Sub
