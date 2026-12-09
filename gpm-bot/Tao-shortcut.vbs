' Tao shortcut "GPM Bot" ngay trong thu muc nay (co icon, ghim duoc vao taskbar).
' Chay lai file nay neu ban chuyen thu muc tool sang cho khac.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)

' Tim pythonw.exe (nam canh python.exe)
pyw = ""
Set ex = sh.Exec("cmd /c where pythonw")
Do While Not ex.StdOut.AtEndOfStream
  line = Trim(ex.StdOut.ReadLine())
  If pyw = "" And InStr(LCase(line), "windowsapps") = 0 And fso.FileExists(line) Then pyw = line
Loop
If pyw = "" Then
  MsgBox "Khong tim thay pythonw.exe. Hay cai Python (tich 'Add python.exe to PATH') roi chay lai.", 16, "GPM Bot"
  WScript.Quit 1
End If

Set lnk = sh.CreateShortcut(here & "\GPM Bot.lnk")
lnk.TargetPath = pyw
lnk.Arguments = """" & here & "\app.py"""
lnk.WorkingDirectory = here
lnk.IconLocation = here & "\gpm_bot\static\icon.ico"
lnk.Description = "GPM Bot"
lnk.WindowStyle = 1
lnk.Save

If WScript.Arguments.Count = 0 Then
  MsgBox "Da tao shortcut 'GPM Bot' trong thu muc tool." & vbCrLf & vbCrLf & _
         "Ghim vao taskbar: bam chuot phai vao shortcut > Show more options > Pin to taskbar.", 64, "GPM Bot"
End If
