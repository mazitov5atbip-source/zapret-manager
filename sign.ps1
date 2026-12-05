# -*- coding: utf-8 -*-
[CmdletBinding()]
param(
    [string]$Path = "dist\ZapretManager.exe",
    [string]$Pfx,
    [string]$Password,
    [string]$Thumbprint
)

$ErrorActionPreference = "Stop"

function Find-SignTool {
    $candidates = @()
    if (${env:ProgramFiles(x86)}) {
        $candidates += Get-ChildItem -Path "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -match "x64" }
    }
    $candidates += Get-ChildItem -Path "$env:ProgramFiles\Windows Kits\10\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -match "x64" }
    $candidates | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
}

$signTool = Find-SignTool
if (-not $signTool) {
    throw "signtool.exe не найден. Установите Windows SDK."
}
if (-not (Test-Path -LiteralPath $Path)) {
    throw "Файл не найден: $Path"
}

$arguments = @("sign", "/fd", "SHA256", "/tr", "http://timestamp.digicert.com", "/td", "SHA256")
if ($Thumbprint) {
    $arguments += @("/sha1", $Thumbprint)
} elseif ($Pfx) {
    $arguments += @("/f", $Pfx)
    if ($Password) {
        $arguments += @("/p", $Password)
    }
} else {
    throw "Укажите -Pfx/-Password или -Thumbprint."
}
$arguments += $Path

& $signTool @arguments
if ($LASTEXITCODE -ne 0) {
    throw "signtool завершился с кодом $LASTEXITCODE"
}
& $signTool verify /pa /v $Path
Write-Host "Подпись и проверка завершены: $Path" -ForegroundColor Green
