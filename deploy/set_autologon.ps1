# Turns on automatic Windows logon for Administrator, so MT5 and the bridge start by themselves after a reboot.
# Uses Microsoft Sysinternals Autologon, which stores the password encrypted (LSA secret), not in plain text.
$ErrorActionPreference = 'Stop'
$exe = 'C:\trader\tools\Autologon64.exe'
if (-not (Test-Path $exe)) {
  New-Item -ItemType Directory -Force C:\trader\tools | Out-Null
  [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
  Invoke-WebRequest 'https://download.sysinternals.com/files/AutoLogon.zip' -OutFile C:\trader\tools\AutoLogon.zip -UseBasicParsing
  Expand-Archive C:\trader\tools\AutoLogon.zip C:\trader\tools -Force; Remove-Item C:\trader\tools\AutoLogon.zip
}
$sig = Get-AuthenticodeSignature $exe
if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Microsoft') { throw "Autologon signature not valid Microsoft: $($sig.Status)" }
Write-Host "Autologon: signerad av Microsoft ($($sig.Status))"
$pw = Read-Host "Windows-lösenord för $env:COMPUTERNAME\Administrator" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($pw))
& $exe Administrator $env:COMPUTERNAME $plain /accepteula | Out-Null
Remove-Variable plain
$v = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
if ($v.AutoAdminLogon -eq '1' -and $v.DefaultUserName -eq 'Administrator') { Write-Host 'Autologon är på.' -ForegroundColor Green }
else { Write-Host 'Autologon verkar inte ha slagits på.' -ForegroundColor Red }
