# Usage: api.ps1 <METHOD> <path> [json-body]  - calls the local bridge with the key from .env (key never printed)
param([string]$Method='GET', [string]$Path='/health', [string]$Body='')
$key = ((Get-Content C:\trader\bridge\.env | Where-Object { $_ -match '^BRIDGE_API_KEY=' }) -replace '^BRIDGE_API_KEY=','').Trim()
$h = @{ Authorization = "Bearer $key" }
try {
  if ($Body) { $r = Invoke-WebRequest "http://127.0.0.1:8000$Path" -Method $Method -Headers $h -Body $Body -ContentType 'application/json' -UseBasicParsing }
  else { $r = Invoke-WebRequest "http://127.0.0.1:8000$Path" -Method $Method -Headers $h -UseBasicParsing }
  "$($r.StatusCode) $($r.Content)"
} catch {
  $resp = $_.Exception.Response
  if ($resp) { "$([int]$resp.StatusCode) $($_.ErrorDetails.Message)" } else { "ERR $_" }
}
