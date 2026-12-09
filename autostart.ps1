# Richtet RCT Control so ein, dass es bei der Windows-Anmeldung unsichtbar im Hintergrund startet.
# Nötig, damit die Netzlade-Zeitpläne auch laufen, wenn du die Oberfläche nicht geöffnet hast.
#   .\autostart.ps1            -> einrichten
#   .\autostart.ps1 -Remove    -> wieder entfernen
param([switch]$Remove)
$ErrorActionPreference = "Stop"
$taskName = "RCT Control"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "Autostart entfernt."
    return
}

$pythonw = Join-Path $PSScriptRoot ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "Bitte zuerst einmal .\start.ps1 ausführen (richtet die Umgebung ein)." }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m rctcontrol" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "RCT Control: Batteriesteuerung und Netzladen (http://127.0.0.1:8765)" -Force | Out-Null
Start-ScheduledTask -TaskName $taskName
Write-Host "Autostart eingerichtet und gestartet. Oberfläche: http://127.0.0.1:8765"
Write-Host "Hinweis: Der PC darf zu den Ladezeiten nicht im Energiesparmodus sein."
