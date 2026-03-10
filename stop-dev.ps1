# stop-dev.ps1 — Stop all SIP Document Analyzer dev services
#
# Stops Docker infrastructure (Postgres + Redis).
# App service windows must be closed manually (just close the PowerShell windows).

$root = $PSScriptRoot
Set-Location $root

Write-Host "Stopping Docker infrastructure (Postgres + Redis)..." -ForegroundColor Cyan
docker compose stop postgres redis
Write-Host "Done." -ForegroundColor Green
Write-Host ""
Write-Host "Close the individual service windows (Query API, Ingestion API, etc.) to stop those."
