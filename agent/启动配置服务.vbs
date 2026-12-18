' ============================================================
' Config UI background launcher (no console window).
' Double-click this file to start the local config service.
' Once running, open the front-end page and click "Save" to
' write configuration into complaints.db.
'
' Robust pythonw.exe resolution:
'   1) PATH
'   2) %USERPROFILE%\.workbuddy\binaries\python\versions\*\pythonw.exe
'   3) %LOCALAPPDATA%\Programs\Python\Python*\pythonw.exe
'   4) python.exe in PATH -> sibling pythonw.exe
' The script also self-checks /api/status and reports failures via MsgBox.
' ============================================================
Option Explicit

Const PORT = "8765"
Dim ws, fso, workDir, script, pyw, cmd, i, ok

Set ws  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

workDir = fso.GetParentFolderName(WScript.ScriptFullName)
script  = fso.BuildPath(workDir, "webui_server.py")

' If the service is already listening, do nothing.
If ServiceAlive() Then WScript.Quit 0

' Prefer the Windows scheduled task (independent from any terminal session,
' so it will not be killed when the current shell / IDE session ends).
If TaskExists() Then
    ws.Run "schtasks /Run /TN ""ComplaintAgentConfigUI""", 0, False
    For i = 1 To 20
        WScript.Sleep 400
        If ServiceAlive() Then WScript.Quit 0
    Next
End If

pyw = FindPythonw()
If pyw = "" Then
    MsgBox "找不到 pythonw.exe。" & vbCrLf & _
           "请确认已安装 Python，或把 pythonw.exe 所在目录加入 PATH 后重试。", _
           vbExclamation, "配置服务启动失败"
    WScript.Quit 1
End If

cmd = """" & pyw & """ """ & script & """ " & PORT
ws.CurrentDirectory = workDir
' window style 0 = hidden, False = do not wait -> detached process
ws.Run cmd, 0, False

' Wait up to ~8s for the service to answer; report clear error if not.
For i = 1 To 20
    WScript.Sleep 400
    If ServiceAlive() Then ok = True : Exit For
Next

If Not ok Then
    MsgBox "配置服务启动超时。" & vbCrLf & _
           "pythonw: " & pyw & vbCrLf & _
           "脚本: " & script & vbCrLf & _
           "请双击 agent 目录下的「启动配置服务.vbs」重试，或查看是否被安全软件拦截。", _
           vbExclamation, "配置服务启动失败"
    WScript.Quit 1
End If
WScript.Quit 0

Function TaskExists()
    Dim rc
    On Error Resume Next
    rc = ws.Run("schtasks /Query /TN ""ComplaintAgentConfigUI""", 0, True)
    TaskExists = (Err.Number = 0 And rc = 0)
    On Error GoTo 0
End Function

' ------------------------------------------------------------
Function ServiceAlive()
    Dim http
    On Error Resume Next
    ServiceAlive = False
    Set http = CreateObject("MSXML2.XMLHTTP")
    If Err.Number <> 0 Then Exit Function
    http.Open "GET", "http://127.0.0.1:" & PORT & "/api/status", False
    http.Send
    If Err.Number = 0 Then
        If http.Status = 200 Then ServiceAlive = True
    End If
    On Error GoTo 0
End Function

Function FindPythonw()
    Dim p, p2, exe
    On Error Resume Next
    FindPythonw = ""

    ' 1) PATH
    For Each p In Split(ws.ExpandEnvironmentStrings("%PATH%"), ";")
        p2 = Trim(p)
        If p2 <> "" Then
            exe = fso.BuildPath(p2, "pythonw.exe")
            If fso.FileExists(exe) Then FindPythonw = exe : Exit Function
        End If
    Next

    ' 2) WorkBuddy bundled python versions
    FindPythonw = SearchTree(ws.ExpandEnvironmentStrings("%USERPROFILE%") & "\.workbuddy\binaries\python\versions", "pythonw.exe", 2)
    If FindPythonw <> "" Then Exit Function

    ' 3) Standard per-user / system Python installs
    FindPythonw = SearchTree(ws.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python", "pythonw.exe", 2)
    If FindPythonw <> "" Then Exit Function
    FindPythonw = SearchTree("C:\", "pythonw.exe", 1)
    If FindPythonw <> "" Then Exit Function

    ' 4) python.exe in PATH -> sibling pythonw.exe
    For Each p In Split(ws.ExpandEnvironmentStrings("%PATH%"), ";")
        p2 = Trim(p)
        If p2 <> "" Then
            exe = fso.BuildPath(p2, "python.exe")
            If fso.FileExists(exe) Then
                exe = fso.BuildPath(p2, "pythonw.exe")
                If fso.FileExists(exe) Then FindPythonw = exe : Exit Function
            End If
        End If
    Next
    On Error GoTo 0
End Function

Function SearchTree(root, leaf, maxDepth)
    Dim d, sub, f, found
    On Error Resume Next
    SearchTree = ""
    If maxDepth < 0 Then Exit Function
    If Not fso.FolderExists(root) Then Exit Function
    Set d = fso.GetFolder(root)
    For Each f In d.Files
        If LCase(f.Name) = LCase(leaf) Then SearchTree = f.Path : Exit Function
    Next
    If maxDepth = 0 Then Exit Function
    For Each sub In d.SubFolders
        found = SearchTree(sub.Path, leaf, maxDepth - 1)
        If found <> "" Then SearchTree = found : Exit Function
    Next
    On Error GoTo 0
End Function
