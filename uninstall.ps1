# -*- coding: utf-8 -*-
[CmdletBinding()]
param(
    [switch]$KeepData
)

$ErrorActionPreference = "SilentlyContinue"
$appDir = Join-Path $env:LOCALAPPDATA "ZapretManager"

Write-Host "Stopping Zapret Manager..." -ForegroundColor Cyan
Get-Process -Name ZapretManager | Stop-Process -Force
Start-Sleep -Milliseconds 700
& taskkill.exe /F /IM winws.exe | Out-Null
& taskkill.exe /F /IM winws2.exe | Out-Null
Start-Sleep -Milliseconds 500

Write-Host "Removing autostart task..." -ForegroundColor Cyan
& schtasks.exe /Delete /TN ZapretManager /F | Out-Null

Write-Host "Removing desktop shortcut..." -ForegroundColor Cyan
$desktop = [Environment]::GetFolderPath("Desktop")
Remove-Item -LiteralPath (Join-Path $desktop "Zapret Manager.lnk") -Force

Write-Host "Removing QUIC firewall rules..." -ForegroundColor Cyan
Get-NetFirewallRule -DisplayName "ZapretManager-QUIC-*" | Remove-NetFirewallRule

if ($KeepData) {
    Write-Host "Keeping config.json and logs: $appDir" -ForegroundColor Yellow
} else {
    Write-Host "Removing application data: $appDir" -ForegroundColor Cyan
    Remove-Item -LiteralPath $appDir -Recurse -Force
}

Write-Host ""
Write-Host "Zapret Manager removed. The zapret-discord-youtube folder was not touched." -ForegroundColor Green
