# -*- coding: utf-8 -*-
[CmdletBinding()]
param(
    [string]$ZapretRoot = "",
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if (-not $SkipInstall) {
    Write-Host "Installing dependencies..." -ForegroundColor Cyan
    python -m pip install --upgrade -r requirements-build.txt
}

Write-Host "Generating icon..." -ForegroundColor Cyan
python tools\make_icon.py

Write-Host "Building single exe with PyInstaller..." -ForegroundColor Cyan
python -m PyInstaller --noconfirm --clean ZapretManager.spec

$exe = Join-Path $PSScriptRoot "dist\ZapretManager.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    throw "Build failed: $exe not found"
}

Write-Host ""
Write-Host "Done: $exe" -ForegroundColor Green
Write-Host ("Size: {0:N1} MB" -f ((Get-Item -LiteralPath $exe).Length / 1MB))

if ($ZapretRoot) {
    if (-not (Test-Path -LiteralPath (Join-Path $ZapretRoot "bin\winws.exe"))) {
        throw "Folder '$ZapretRoot' has no bin\winws.exe"
    }
    Copy-Item -LiteralPath $exe -Destination $ZapretRoot -Force
    Write-Host "Copied to $ZapretRoot" -ForegroundColor Green
}
