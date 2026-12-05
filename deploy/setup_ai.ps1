# AI assistant: install Claude Code and Codex for the user that runs the bridge (Administrator), point the
# bridge at their .exe files and show how to log in with the subscriptions. Safe to run again.
#   ssh <your-server>   then   powershell -ExecutionPolicy Bypass -File C:\trader\setup_ai.ps1
$ErrorActionPreference = 'Stop'
$envFile = 'C:\trader\bridge\.env'

function Set-EnvLine($name, $value) {
  $lines = @(Get-Content $envFile -ErrorAction SilentlyContinue | Where-Object { $_ -notmatch "^$name=" })
  $lines += "$name=$value"
  [IO.File]::WriteAllLines($envFile, [string[]]$lines)   # UTF-8 without BOM (a BOM would break the first key)
}

# --- Claude Code (native build, no Node needed) ---
$claude = Join-Path $env:USERPROFILE '.local\bin\claude.exe'
if (-not (Test-Path $claude)) {
  'Installerar Claude Code...'
  Invoke-RestMethod https://claude.ai/install.ps1 | Invoke-Expression
}
if (-not (Test-Path $claude)) { throw "Hittar inte $claude efter installationen" }
Set-EnvLine 'CLAUDE_BIN' $claude
"Claude Code: $claude"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
  'OBS: Git for Windows saknas. Claude Code på Windows kan kräva det (git-bash) - installera från https://git-scm.com om claude inte startar.'
}

# --- Codex (npm package that ships a native codex.exe) ---
$env:PATH = "C:\Program Files\nodejs;$env:APPDATA\npm;$env:PATH"
$npmRoot = Join-Path $env:APPDATA 'npm\node_modules\@openai'
$codex = Get-ChildItem $npmRoot -Recurse -Filter codex.exe -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $codex) {
  'Installerar Codex...'
  & npm.cmd install -g @openai/codex --no-audit --no-fund --loglevel=error
  $codex = Get-ChildItem $npmRoot -Recurse -Filter codex.exe -ErrorAction SilentlyContinue | Select-Object -First 1
}
if (-not $codex) { throw "Hittar inte codex.exe under $npmRoot" }
Set-EnvLine 'CODEX_BIN' $codex.FullName
"Codex: $($codex.FullName)"

# --- restart the bridge so it reads the new paths ---
Stop-ScheduledTask 'Trader Bridge' -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'app\.main|run_bridge' } | ForEach-Object { Stop-Process $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep 2
Start-ScheduledTask 'Trader Bridge'
'Bridgen omstartad.'

''
'Logga in (en gång, som den här användaren):'
"  Claude:  & '$claude' auth login        (välj Claude-konto Pro/Max, öppna länken, klistra in koden)"
"  ChatGPT: & '$($codex.FullName)' login --device-auth   (öppna länken, ange koden, logga in med ChatGPT)"
'Kontrollera sedan under Inställningar i appen.'
