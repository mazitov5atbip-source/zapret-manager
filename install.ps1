# -*- coding: utf-8 -*-
[CmdletBinding()]
param(
    [switch]$Build,
    [string]$Name = "Zapret Manager"
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

if ($Build) {
    & (Join-Path $PSScriptRoot "build.ps1")
}

$built = Join-Path $PSScriptRoot "dist\ZapretManager.exe"
if (-not (Test-Path -LiteralPath $built)) {
    throw "Не найден $built. Соберите приложение: .\build.ps1"
}

$targetDir = Join-Path $env:LOCALAPPDATA "ZapretManager"
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
$installed = Join-Path $targetDir "ZapretManager.exe"
$stale = Join-Path $targetDir "ZapretManager.old.exe"

# Подчищаем exe предыдущей версии, если он уже не запущен.
if (Test-Path -LiteralPath $stale) {
    Remove-Item -LiteralPath $stale -Force -ErrorAction SilentlyContinue
}

$hot = $false
try {
    Copy-Item -LiteralPath $built -Destination $installed -Force
}
catch {
    # exe запущен и занят: переименовываем старую копию и кладём новую рядом.
    if (-not (Test-Path -LiteralPath $installed)) {
        throw
    }
    Rename-Item -LiteralPath $installed -NewName "ZapretManager.old.exe" -Force
    Copy-Item -LiteralPath $built -Destination $installed -Force
    $hot = $true
}

$desktop = [Environment]::GetFolderPath("Desktop")
$lnk = Join-Path $desktop "$Name.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnk)
$shortcut.TargetPath = $installed
$shortcut.WorkingDirectory = $targetDir
$shortcut.IconLocation = "$installed,0"
$shortcut.Description = "Автоподбор рабочей стратегии zapret (обход DPI)"
$shortcut.Save()

Write-Host ""
Write-Host "Установлено: $installed" -ForegroundColor Green
Write-Host "Ярлык:       $lnk" -ForegroundColor Green
Write-Host "Config.json и логи будут здесь: $targetDir" -ForegroundColor DarkGray
if ($hot) {
    Write-Host ""
    Write-Host "Приложение было запущено. Новая версия начнёт работать после перезапуска;" -ForegroundColor Yellow
    Write-Host "старый файл ZapretManager.old.exe удалится при следующей установке." -ForegroundColor Yellow
}
