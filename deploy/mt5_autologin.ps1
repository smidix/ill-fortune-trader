# Makes MT5 log in to the saved account and keep Algo Trading on at every start.
# The password itself stays in MT5's own encrypted accounts.dat; only login number and server go in common.ini.
param([Parameter(Mandatory=$true)][string]$Login, [Parameter(Mandatory=$true)][string]$Server)
$ErrorActionPreference = 'Stop'
$dir = Get-ChildItem 'C:\Users\Administrator\AppData\Roaming\MetaQuotes\Terminal' -Directory | Where-Object { Test-Path "$($_.FullName)\config\common.ini" } | Select-Object -First 1
$f = "$($dir.FullName)\config\common.ini"
# MT5 rewrites common.ini on exit, so stop it first
Stop-ScheduledTask 'Trader Bridge'
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'app\.main' } | ForEach-Object { Stop-Process $_.ProcessId -Force -ErrorAction SilentlyContinue }
Stop-ScheduledTask 'Trader MT5'
Get-Process terminal64 -ErrorAction SilentlyContinue | ForEach-Object { $_.CloseMainWindow() | Out-Null }
Start-Sleep 8
Get-Process terminal64 -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 2
$lines = Get-Content $f -Encoding Unicode | Where-Object { $_ -notmatch '^(Login|Server)=' }
$out = New-Object System.Collections.Generic.List[string]
foreach ($l in $lines) {
  if ($l -eq '[Experts]') { continue }
  $out.Add($l)
  if ($l -eq '[Common]') { $out.Add("Login=$Login"); $out.Add("Server=$Server") }
}
$out = $out | Where-Object { $_ -notmatch '^(Enabled|AllowLiveTrading|AllowDllImport)=' }
$out += '[Experts]', 'Enabled=1', 'AllowLiveTrading=1', 'AllowDllImport=0'
[IO.File]::WriteAllLines($f, $out, [Text.Encoding]::Unicode)
'common.ini updated'
Start-ScheduledTask 'Trader MT5'; Start-Sleep 25
Start-ScheduledTask 'Trader Bridge'; Start-Sleep 15
& C:\trader\api.ps1 GET /health
