# Server side of deploy.sh. Copies code from C:\trader\src into place, installs deps, restarts services.
param([string]$What = 'all', [string]$Rev = '')
$ErrorActionPreference = 'Stop'
function Stop-Task($name, $match) {
  Stop-ScheduledTask $name -ErrorAction SilentlyContinue
  Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match $match } | ForEach-Object { Stop-Process $_.ProcessId -Force -ErrorAction SilentlyContinue }
  Start-Sleep 2
}
function Restart-Task($name, $match) { Stop-Task $name $match; Start-ScheduledTask $name }
# Pause the watchdog so it doesn't restart a service halfway through a deploy
Disable-ScheduledTask -TaskName 'Trader Watchdog' -ErrorAction SilentlyContinue | Out-Null
try {
Copy-Item C:\trader\src\deploy\run_web.ps1, C:\trader\src\deploy\api.ps1, C:\trader\src\deploy\set_password.ps1, C:\trader\src\deploy\watchdog.ps1, C:\trader\src\deploy\run_bridge.pyw, C:\trader\src\deploy\setup_ai.ps1, C:\trader\src\deploy\setup_agent_terminal.ps1, C:\trader\src\deploy\run_agent.pyw C:\trader\ -Force
if ($What -in 'bridge','all') {
  # /MIR removes files deleted from the repo; secrets, databases and the venv are excluded (and so never deleted)
  robocopy C:\trader\src\bridge C:\trader\bridge /MIR /NFL /NDL /NJH /NJS /XF .env *.db /XD .venv __pycache__ .pytest_cache | Out-Null
  & C:\trader\bridge\.venv\Scripts\pip install -q -r C:\trader\bridge\requirements.txt
  # agent workers are child processes of the bridge but outlive it: stop them too, the bridge's AgentHost
  # starts them again with the new code (their MT5 terminals keep running)
  Restart-Task 'Trader Bridge' 'app\.main|run_bridge|app\.worker'
  # agent terminals run the same bridge code
  Get-ScheduledTask -TaskName 'Trader Agent *' -ErrorAction SilentlyContinue | ForEach-Object {
    $login = $_.TaskName -replace '^Trader Agent ', ''
    Restart-Task $_.TaskName "run_agent\.pyw $login"
  }
  'bridge deployed'
}
if ($What -in 'web','all') {
  Stop-Task 'Trader Web' 'next.+start'   # running app locks files npm needs to replace
  robocopy C:\trader\src\web C:\trader\web /MIR /NFL /NDL /NJH /NJS /XF .env.local /XD .data node_modules .next | Out-Null
  Push-Location C:\trader\web
  $env:PATH = "C:\Program Files\nodejs;$env:PATH"
  $ErrorActionPreference = 'Continue'
  & npm.cmd ci --no-audit --no-fund --loglevel=error 2>&1 | ForEach-Object { "$_" } | Select-Object -Last 3
  $env:NEXT_PUBLIC_BUILD_ID = "$Rev $(Get-Date -Format 'yyyy-MM-dd HH:mm')"
  cmd /c "npm run build > C:\trader\logs\build.log 2>&1"
  $built = $LASTEXITCODE -eq 0
  $ErrorActionPreference = 'Stop'
  Pop-Location
  if (-not $built) { Get-Content C:\trader\logs\build.log -Tail 25; throw 'WEB BUILD FAILED - see C:\trader\logs\build.log' }
  Start-ScheduledTask 'Trader Web'
  'web deployed'
}
Copy-Item C:\trader\src\deploy\Caddyfile C:\trader\caddy\Caddyfile -Force
$ErrorActionPreference = 'Continue'   # caddy logs to stderr
& C:\trader\caddy\caddy.exe reload --config C:\trader\caddy\Caddyfile --adapter caddyfile 2>&1 | ForEach-Object { "$_" } | Where-Object { $_ -match '"level":"error"' }
'caddy reloaded'
} finally {
  Enable-ScheduledTask -TaskName 'Trader Watchdog' -ErrorAction SilentlyContinue | Out-Null
}
