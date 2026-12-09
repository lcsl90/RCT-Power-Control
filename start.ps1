# RCT Control starten (legt beim ersten Mal die Python-Umgebung an).
#   .\start.ps1                 -> normal starten und Browser öffnen
#   .\start.ps1 -ReadOnly       -> Nur-Lese-Modus (es wird nichts geschrieben)
#   .\start.ps1 -Simulate       -> mit simuliertem Wechselrichter ausprobieren
#   .\start.ps1 -NoBrowser      -> ohne Browser (z. B. für den Autostart)
param(
    [switch]$ReadOnly,
    [switch]$Simulate,
    [switch]$NoBrowser,
    [string]$Inverter = "",
    [int]$Port = 8765
)
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "Richte Python-Umgebung ein (einmalig) ..."
    py -m venv .venv
    if (-not $?) { throw "Python 3.10+ wird benötigt (https://www.python.org/downloads/)" }
}
# Abhängigkeiten (nach)installieren, wenn requirements.txt neuer ist als die letzte Installation
$stamp = Join-Path $PSScriptRoot ".venv\requirements.stamp"
if (-not (Test-Path $stamp) -or (Get-Item "requirements.txt").LastWriteTime -gt (Get-Item $stamp).LastWriteTime) {
    Write-Host "Installiere Abhängigkeiten ..."
    & $python -m pip install --disable-pip-version-check -q -r requirements.txt
    if (-not $?) { throw "Installation der Abhängigkeiten fehlgeschlagen" }
    Set-Content -Path $stamp -Value (Get-Date -Format o) -Encoding utf8
}

$arguments = @("-m", "rctcontrol", "--port", $Port)
if ($ReadOnly) { $arguments += "--read-only" }
if ($Simulate) { $arguments += "--simulate" }
if ($Inverter) { $arguments += @("--inverter", $Inverter) }
if (-not $NoBrowser) { $arguments += "--open" }
& $python @arguments
