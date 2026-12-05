# Creates C:\trader\web\.env.local on the server. Reads SUPABASE_* and SESSION_SECRET lines from stdin;
# takes the bridge key from the bridge's own .env so it never travels over the network.
$ErrorActionPreference = 'Stop'
$f = 'C:\trader\web\.env.local'
if (Test-Path $f) { 'web .env.local already exists - left unchanged'; exit 0 }
$in = [Console]::In.ReadToEnd() -split "`r?`n" | Where-Object { $_ -match '^(SUPABASE_URL|SUPABASE_SERVICE_ROLE_KEY|SESSION_SECRET)=' }
$key = ((Get-Content C:\trader\bridge\.env | Where-Object { $_ -match '^BRIDGE_API_KEY=' }) -replace '^BRIDGE_API_KEY=','').Trim()
$lines = @(
  'BRIDGE_URL=http://127.0.0.1:8000',
  "BRIDGE_API_KEY=$key",
  'APP_PASSWORD=',
  'NEXT_PUBLIC_BRIDGE_WS_URL=wss://trader.example.com/ws'
) + $in
[IO.File]::WriteAllLines($f, $lines, (New-Object Text.UTF8Encoding($false)))
icacls $f /inheritance:r /grant "*S-1-5-32-544:F" /grant "SYSTEM:F" | Out-Null
"wrote .env.local with: " + (($lines | ForEach-Object { ($_ -split '=')[0] }) -join ', ')
