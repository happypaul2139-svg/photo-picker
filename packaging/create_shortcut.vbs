Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
desktop = sh.SpecialFolders("Desktop")
Set sc = sh.CreateShortcut(desktop & "\拾光相册助手.lnk")
sc.TargetPath = dir & "\安装并启动.bat"
sc.WorkingDirectory = dir
If fso.FileExists(dir & "\icon.ico") Then
  sc.IconLocation = dir & "\icon.ico,0"
End If
sc.Description = "拾光相册助手 - 本地离线选片与网盘同步"
sc.Save
MsgBox "已在桌面创建「拾光相册助手」快捷方式！", 64, "拾光相册助手"
