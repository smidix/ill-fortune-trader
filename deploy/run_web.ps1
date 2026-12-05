# Keeps the Next.js app running on 127.0.0.1:3000; restarts it if it exits. Started at boot by the "Trader Web" task.
Set-Location C:\trader\web
$env:NODE_ENV = 'production'
while ($true) {
  "$(Get-Date -Format s) starting web" | Out-File -Append C:\trader\logs\web.log
  & 'C:\Program Files\nodejs\node.exe' node_modules\next\dist\bin\next start -H 127.0.0.1 -p 3000 *>> C:\trader\logs\web.log
  Start-Sleep -Seconds 5
}
