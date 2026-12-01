param(
    [string]$Version = "0.1.0"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$env:UV_SYSTEM_CERTS = "1"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv not found"
}

$name = "Praverana"
$dist = Join-Path $root "dist"
$stage = Join-Path $dist "praverana-$Version-win64"
$zip = Join-Path $dist "praverana-$Version-win64.zip"

Write-Host "Building $name $Version..."
& uv run --with pyinstaller pyinstaller `
    --noconfirm --clean --onefile --console --name $name `
    --add-data "app/ui;ui" `
    --add-data "data;data" `
    --paths "scripts" `
    --hidden-import clause `
    --hidden-import common `
    --hidden-import composition `
    --hidden-import norm_check `
    --collect-all fastapi `
    --collect-all starlette `
    --collect-all uvicorn `
    --collect-all pydantic `
    --collect-all docx `
    --collect-all pypdf `
    --collect-all openpyxl `
    --collect-all multipart `
    app/server.py

if (-not (Test-Path (Join-Path $dist "$name.exe"))) {
    throw "PyInstaller did not produce $name.exe"
}

if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force -Path $stage | Out-Null
Copy-Item (Join-Path $dist "$name.exe") (Join-Path $stage "$name.exe")
Copy-Item (Join-Path $root "packaging\start-portable.cmd") (Join-Path $stage "start-praverana.cmd")
Copy-Item (Join-Path $root "packaging\README-portable.md") (Join-Path $stage "README.md")
Copy-Item (Join-Path $root "LICENSE") (Join-Path $stage "LICENSE")
if (Test-Path (Join-Path $root "SECURITY.md")) {
    Copy-Item (Join-Path $root "SECURITY.md") (Join-Path $stage "SECURITY.md")
}

if (Test-Path $zip) { Remove-Item -Force $zip }
Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $zip -CompressionLevel Optimal
$hash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
$hashLine = "$hash  $(Split-Path -Leaf $zip)"
Set-Content -Path "$zip.sha256" -Value $hashLine -Encoding ASCII

Write-Host "Built: $zip"
Write-Host "SHA256: $hash"
Write-Host "Stage: $stage"
