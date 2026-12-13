# Registers and starts Quince's Session-1 Universal Ctrl+Q Hotkey Bridge without elevation.
$ErrorActionPreference = "Stop"

$quinceRoot = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $quinceRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    $pythonw = Join-Path $quinceRoot ".venv\Scripts\python.exe"
}
$bridgeScript = Join-Path $quinceRoot "hotkey_bridge.py"
$runKeyPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$cmdValue = "`"$pythonw`" `"$bridgeScript`""

Set-ItemProperty -Path $runKeyPath -Name "QuinceHotkeyBridge" -Value $cmdValue

# Also register an Interactive-logon Scheduled Task so Session-0 starters (start.bat / Control Center)
# can trigger Session-1 launch cleanly via `schtasks /run /tn "Quince Hotkey Bridge"`.
try {
    $action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$bridgeScript`"" -WorkingDirectory $quinceRoot
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 365) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "Quince Hotkey Bridge" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
} catch {
    Write-Warning "Could not register Scheduled Task 'Quince Hotkey Bridge': $_"
}

$existing = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' or Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*hotkey_bridge.py*" }
if (-not $existing) {
    try {
        schtasks.exe /run /tn "Quince Hotkey Bridge" | Out-Null
    } catch {
        Start-Process -FilePath $pythonw -ArgumentList "`"$bridgeScript`"" -WorkingDirectory $quinceRoot -WindowStyle Hidden
    }
}

Write-Host "Registered HKCU Run + Interactive Task 'Quince Hotkey Bridge' and started Session-1 Ctrl+Q listener."
