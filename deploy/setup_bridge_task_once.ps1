# Bridge task: pythonw supervisor (no console), at logon of the Administrator session (MT5 runs there).
$ErrorActionPreference = 'Stop'
$user = "$env:COMPUTERNAME\Administrator"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = 'PT30S'
$action = New-ScheduledTaskAction -Execute 'C:\trader\bridge\.venv\Scripts\pythonw.exe' -Argument 'C:\trader\run_bridge.pyw' -WorkingDirectory 'C:\trader\bridge'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'Trader Bridge' -Trigger $trigger -Action $action -Principal $principal -Settings $settings -Force | Out-Null
'Trader Bridge task now runs pythonw run_bridge.pyw'
