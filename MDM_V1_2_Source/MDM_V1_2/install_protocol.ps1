$ErrorActionPreference = 'Stop'
$scheme = 'HKCU:\Software\Classes\mdm'
$commandKey = Join-Path $scheme 'shell\open\command'
$runner = Join-Path $PSScriptRoot 'run_mdm.bat'
New-Item -Path $commandKey -Force | Out-Null
Set-Item -Path $scheme -Value 'URL:MOIZ DOWNLOAD MANAGER Protocol'
New-ItemProperty -Path $scheme -Name 'URL Protocol' -Value '' -PropertyType String -Force | Out-Null
$command = '"' + $runner + '" "%1"'
Set-Item -Path $commandKey -Value $command
Write-Host 'MDM URL protocol registered for the current Windows user.' -ForegroundColor Green
Write-Host "Handler: $runner"
