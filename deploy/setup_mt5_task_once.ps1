# Starts MT5 at logon. No /config argument: a start config makes MT5 skip logging in to the saved account.
# Algo Trading is remembered by MT5 itself once switched on in the toolbar.
$ErrorActionPreference = 'Stop'
$user = "$env:COMPUTERNAME\Administrator"
$action = New-ScheduledTaskAction -Execute 'C:\Program Files\PU Prime MT5 Terminal\terminal64.exe'
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName 'Trader MT5' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
# Server Manager pops up at every logon on Windows Server; not needed here
Get-ScheduledTask -TaskName ServerManager -ErrorAction SilentlyContinue | Disable-ScheduledTask | Out-Null
'Trader MT5 task updated (no start config); Server Manager autostart disabled'
