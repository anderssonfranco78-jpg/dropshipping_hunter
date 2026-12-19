' Dropshipping Hunter - Sincronizador PC <-> GitHub 100% invisible (cero ventanas negras)
' Lanzado por la Tarea Programada "DropshippingHunter_SyncGitHub" con: wscript.exe //B //Nologo
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
pyScript  = fso.BuildPath(scriptDir, "sync_github_silencioso.py")
pythonw   = "C:\Users\ander\AppData\Local\Python\pythoncore-3.14-64\pythonw.exe"
If Not fso.FileExists(pythonw) Then pythonw = "pythonw.exe"
sh.Run """" & pythonw & """ """ & pyScript & """", 0, False
