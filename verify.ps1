# -*- coding: utf-8 -*-
[CmdletBinding()]
param(
    [string]$Path = "dist\ZapretManager.exe"
)

$signTool = Get-ChildItem -Path "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match "x64" } |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 1 -ExpandProperty FullName

if (-not $signTool) {
    throw "signtool.exe не найден. Установите Windows SDK."
}
& $signTool verify /pa /v $Path
if ($LASTEXITCODE -ne 0) {
    throw "Подпись недействительна: $Path"
}
