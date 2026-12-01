# -*- coding: utf-8 -*-
[CmdletBinding()]
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (-not $SkipInstall) {
    Write-Host "Installing dependencies..." -ForegroundColor Cyan
    python -m pip install --upgrade -r requirements-build.txt
}

python tools\make_icon.py
python -m PyInstaller --noconfirm --clean ZapretManagerOnedir.spec

$exe = Join-Path $PSScriptRoot "dist\ZapretManager\ZapretManager.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    throw "Build failed: $exe not found"
}
Write-Host ""
Write-Host "Onedir build: $exe" -ForegroundColor Green
