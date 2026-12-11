param(
    [switch]$OpenBrowser
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'Project virtual environment is missing. Run the setup commands from README.md first.'
}
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot '.env'))) {
    Copy-Item -LiteralPath (Join-Path $projectRoot '.env.example') -Destination (Join-Path $projectRoot '.env')
}

$envFile = Get-Content -LiteralPath (Join-Path $projectRoot '.env')
foreach ($line in $envFile) {
    if ($line -match '^\s*COURSEPILOT_PORT\s*=\s*(\d+)\s*$') { $port = [int]$Matches[1] }
}
if (-not $port) { $port = 8000 }

Write-Output "Starting CoursePilot on http://127.0.0.1:$port"
if ($OpenBrowser) { Start-Process "http://127.0.0.1:$port" }
& $python -m coursepilot
