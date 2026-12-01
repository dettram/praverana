param(
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv not found. Install uv: https://docs.astral.sh/uv/"
}

$url = "http://127.0.0.1:8765/app"
Write-Host "Starting Praverana.by at $url"
$server = Start-Process -FilePath "uv" `
    -ArgumentList @("run", "--frozen", "python", "app/server.py") `
    -WorkingDirectory $root -PassThru -NoNewWindow

Start-Sleep -Seconds 4
if (-not $NoBrowser) {
    Start-Process $url
}
Write-Host "Server PID: $($server.Id). Press Ctrl+C to stop."
$server.WaitForExit()
