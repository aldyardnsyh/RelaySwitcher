Option Explicit

Dim fso, shell, appDir, pythonw, appPy, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

appDir = fso.GetParentFolderName(WScript.ScriptFullName)
pythonw = appDir & "\.venv\Scripts\pythonw.exe"
appPy = appDir & "\app.py"

If Not fso.FileExists(pythonw) Then
    pythonw = "pythonw.exe"
End If

shell.CurrentDirectory = appDir
' pythonw.exe is a Windows GUI subsystem executable (never opens a console window).
' WindowStyle = 1 (SW_SHOWNORMAL) ensures Relay receives proper foreground activation.
cmd = """" & pythonw & """ """ & appPy & """"
shell.Run cmd, 1, False
