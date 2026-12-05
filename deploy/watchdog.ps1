# Runs every minute (task "Trader Watchdog", as SYSTEM). Starts any Trader task that has stopped,
# and restarts the bridge if it stops answering. MT5 and the bridge need the Administrator session
# (Autologon), so they can only be started while that session exists.
$log = 'C:\trader\logs\watchdog.log'
function Note($m) { "$(Get-Date -Format s) $m" | Out-File -Append $log }
$sessionUp = [bool](Get-Process explorer -IncludeUserName -ErrorAction SilentlyContinue | Where-Object UserName -match 'Administrator')
foreach ($t in 'Trader MT5', 'Trader Bridge', 'Trader Web') {
  $task = Get-ScheduledTask $t -ErrorAction SilentlyContinue
  if (-not $task) { continue }
  if ($t -ne 'Trader Web' -and -not $sessionUp) { continue }
  if ($task.State -ne 'Running') { Note "$t was $($task.State) - starting"; Start-ScheduledTask $t }
}
if ($sessionUp -and (Get-ScheduledTask 'Trader Bridge').State -eq 'Running') {
  try { $health = Invoke-RestMethod http://127.0.0.1:8000/health -TimeoutSec 10 }
  catch {
    
    $f = 'C:\trader\logs\watchdog.bridgefail'
    $n = 1 + [int](Get-Content $f -ErrorAction SilentlyContinue)
    if ($n -ge 3) {
      Note "bridge not answering for 3 checks - restarting"
      Stop-ScheduledTask 'Trader Bridge'
      Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'app\.main|run_bridge' } | ForEach-Object { Stop-Process $_.ProcessId -Force -ErrorAction SilentlyContinue }
      Start-ScheduledTask 'Trader Bridge'; $n = 0
    }
    Set-Content $f $n; return
  }
  Remove-Item 'C:\trader\logs\watchdog.bridgefail' -ErrorAction SilentlyContinue
  # Prices frozen for 10+ minutes although the bridge re-initialised MT5: restart the MT5 terminal
  # (at most every 20 minutes). The bridge reconnects to the new terminal by itself.
  if ($health.feed -and -not $health.feed.ok -and $health.feed.stale_min -ge 10 -and (Get-ScheduledTask 'Trader MT5' -ErrorAction SilentlyContinue)) {
    $stamp = 'C:\trader\logs\watchdog.mt5restart'
    $last = Get-Item $stamp -ErrorAction SilentlyContinue
    if (-not $last -or $last.LastWriteTime -lt (Get-Date).AddMinutes(-20)) {
      Note "price feed stale for $($health.feed.stale_min) min ($($health.feed.reason)) - restarting MT5"
      Stop-ScheduledTask 'Trader MT5' -ErrorAction SilentlyContinue
      Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -notmatch 'agents' } | Stop-Process -Force -ErrorAction SilentlyContinue
      Start-Sleep 3
      Start-ScheduledTask 'Trader MT5'
      Set-Content $stamp (Get-Date -Format s)
    }
  }
}
