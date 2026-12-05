# One-time server setup for the web app: scheduled task (at boot, as SYSTEM) and the bridge origin.
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force C:\trader\web | Out-Null
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File C:\trader\run_web.ps1'
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
Register-ScheduledTask -TaskName 'Trader Web' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
$f = 'C:\trader\bridge\.env'
$c = [IO.File]::ReadAllLines($f) -replace '^ALLOWED_ORIGINS=.*', 'ALLOWED_ORIGINS=https://trader.example.com,http://localhost:3000'
[IO.File]::WriteAllLines($f, $c)
'Trader Web task registered; bridge origins updated'
