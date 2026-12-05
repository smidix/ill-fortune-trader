# Agent terminal for ONE MT5 account: a portable copy of the MT5 terminal plus a worker process that runs
# that account's agents. Run once per account that an agent should trade (the account must already be
# saved in the app under Konton, with its password):
#   ssh <your-server>   then   powershell -ExecutionPolicy Bypass -File C:\trader\setup_agent_terminal.ps1 -Login 12345678
param([Parameter(Mandatory = $true)][long]$Login)
$ErrorActionPreference = 'Stop'
$src = 'C:\Program Files\PU Prime MT5 Terminal'
$dir = "C:\trader\mt5-agents\$Login"
$exe = Join-Path $dir 'terminal64.exe'
$user = "$env:COMPUTERNAME\Administrator"
$task = "Trader Agent $Login"

if (-not (Test-Path $exe)) {
  "Kopierar MT5-terminalen till $dir ..."
  New-Item -ItemType Directory -Force $dir | Out-Null
  robocopy $src $dir /E /NFL /NDL /NJH /NJS /XD logs | Out-Null
  if (-not (Test-Path $exe)) { throw "Kopieringen misslyckades: $exe saknas" }
}
if (-not (Test-Path C:\trader\run_agent.pyw)) { throw 'C:\trader\run_agent.pyw saknas - kör deploy först' }

$action = New-ScheduledTaskAction -Execute 'C:\trader\bridge\.venv\Scripts\pythonw.exe' `
  -Argument "C:\trader\run_agent.pyw $Login `"$exe`"" -WorkingDirectory 'C:\trader\bridge'
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = 'PT45S'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $task -Trigger $trigger -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask $task
"Klart: uppgiften '$task' kör agentterminalen ($exe). Logg: C:\trader\logs\agent-$Login.log"
''
'En gång via fjärrskrivbord: öppna den nya terminalen (startar själv) och slå på "Algo Trading" i verktygsfältet,'
'annars nekar MT5 ordrar från Python. Under Agenter i appen ska agenten sedan visa "Agentterminal".'
