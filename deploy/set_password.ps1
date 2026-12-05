# Run on the server (RDP, PowerShell as admin) to set or change the app login password.
$pw = Read-Host 'Nytt lösenord för appen (minst 12 tecken)' -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw))
if ($plain.Length -lt 12) { Write-Host 'För kort - minst 12 tecken.' -ForegroundColor Red; exit 1 }
$f = 'C:\trader\web\.env.local'
$lines = [IO.File]::ReadAllLines($f) | Where-Object { $_ -notmatch '^APP_PASSWORD=' }
$lines += "APP_PASSWORD=$plain"
[IO.File]::WriteAllLines($f, $lines, (New-Object Text.UTF8Encoding($false)))
Remove-Variable plain
Stop-ScheduledTask 'Trader Web'; Get-CimInstance Win32_Process -Filter "Name='node.exe'" | Where-Object CommandLine -match 'next' | ForEach-Object { Stop-Process $_.ProcessId -Force }; Start-ScheduledTask 'Trader Web'
Write-Host 'Lösenordet är bytt och appen startas om.' -ForegroundColor Green
