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

$existing = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe' or Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*hotkey_bridge.py*" }
if (-not $existing) {
    Start-Process -FilePath $pythonw -ArgumentList "`"$bridgeScript`"" -WorkingDirectory $quinceRoot -WindowStyle Hidden
}

Write-Host "Registered HKCU Run entry 'QuinceHotkeyBridge' and ensured Session-1 Ctrl+Q listener is active."
