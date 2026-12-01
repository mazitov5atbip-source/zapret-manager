param(
    [string]$Exe = "$env:LOCALAPPDATA\ZapretManager\ZapretManager.exe"
)

# Создаёт задачу Планировщика: запуск при входе, с наивысшими правами, без UAC.
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Exe)) {
    throw "Не найден $Exe. Сначала установите приложение (install.ps1)."
}

$tr = '"{0}" --autostart' -f $Exe
& schtasks.exe /Create /TN ZapretManager /TR $tr /SC ONLOGON /RL HIGHEST /DELAY 0000:15 /F
if ($LASTEXITCODE -ne 0) {
    throw "schtasks завершился с кодом $LASTEXITCODE"
}
Write-Host "Автозапуск включён: $tr" -ForegroundColor Green
