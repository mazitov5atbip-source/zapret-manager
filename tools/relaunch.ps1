param(
    [string]$Exe = "$env:LOCALAPPDATA\ZapretManager\ZapretManager.exe"
)

# Аккуратно перезапускает Zapret Manager с правами администратора:
# останавливает текущий экземпляр и winws.exe, затем запускает новую версию.
$ErrorActionPreference = "SilentlyContinue"

Get-Process -Name ZapretManager | Stop-Process -Force
Start-Sleep -Milliseconds 800
& taskkill /F /IM winws.exe | Out-Null
Start-Sleep -Milliseconds 800
Start-Process -FilePath $Exe
