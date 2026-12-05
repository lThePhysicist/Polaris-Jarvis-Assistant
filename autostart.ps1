# Jarvis background mode
#   powershell -ExecutionPolicy Bypass -File autostart.ps1 install    -> start Jarvis at every Windows login (no window)
#   powershell -ExecutionPolicy Bypass -File autostart.ps1 uninstall  -> remove it from startup
#   powershell -ExecutionPolicy Bypass -File autostart.ps1 start      -> start it now in the background
#   powershell -ExecutionPolicy Bypass -File autostart.ps1 stop       -> stop the background Jarvis
param([ValidateSet("install", "uninstall", "start", "stop")][string]$Action = "install")

$root    = $PSScriptRoot
$pythonw = Join-Path $root ".venv\Scripts\pythonw.exe"
$lnk     = Join-Path ([Environment]::GetFolderPath("Startup")) "Jarvis.lnk"
$log     = Join-Path $env:USERPROFILE ".jarvis_cache\polaris.log"

if (-not (Test-Path $pythonw)) { Write-Error "Not found: $pythonw (create the .venv first)"; exit 1 }

function Start-Jarvis { Start-Process -FilePath $pythonw -ArgumentList "-m", "polaris.supervisor" -WorkingDirectory $root -WindowStyle Hidden }
function Stop-Jarvis {
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' OR Name='python.exe'" |
        Where-Object { $_.CommandLine -match "-m\s+polaris" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
}

switch ($Action) {
    "install" {
        $sh = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $sh.TargetPath = $pythonw
        $sh.Arguments = "-m polaris.supervisor"
        $sh.WorkingDirectory = $root
        $sh.WindowStyle = 7
        $sh.Description = "Jarvis voice assistant"
        $sh.Save()
        Write-Host "Installed: Jarvis will start at every login. Shortcut: $lnk"
        Start-Jarvis
        Write-Host "Started now in the background. Log: $log"
    }
    "uninstall" { Remove-Item $lnk -ErrorAction SilentlyContinue; Write-Host "Removed from startup." }
    "start"     { Start-Jarvis; Write-Host "Started in the background. Log: $log" }
    "stop"      { Stop-Jarvis; Write-Host "Stopped." }
}
