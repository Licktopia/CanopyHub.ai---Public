# dev.ps1 — Start all SIP Document Analyzer services locally
#
# 1. Starts Postgres + Redis in Docker (infrastructure only)
# 2. Opens a separate PowerShell window for each app service
#
# Run from the project root: .\dev.ps1

$root = $PSScriptRoot
Set-Location $root

# ── Step 1: Start infrastructure (Postgres + Redis) ───────────────────────
Write-Host "Starting infrastructure (Postgres + Redis)..." -ForegroundColor Cyan
docker compose up -d postgres redis
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: docker compose failed. Is Docker Desktop running?" -ForegroundColor Red
    exit 1
}

# Wait for Postgres to be healthy (it runs a healthcheck every 10s)
Write-Host "Waiting for Postgres to be ready..." -ForegroundColor Cyan
$maxWait = 60  # seconds
$elapsed = 0
do {
    Start-Sleep -Seconds 3
    $elapsed += 3
    $status = docker inspect --format="{{.State.Health.Status}}" (docker compose ps -q postgres) 2>$null
} while ($status -ne "healthy" -and $elapsed -lt $maxWait)

if ($status -ne "healthy") {
    Write-Host "ERROR: Postgres did not become healthy within $maxWait seconds." -ForegroundColor Red
    exit 1
}
Write-Host "Postgres is healthy." -ForegroundColor Green

# ── Step 2: Open a window per app service ─────────────────────────────────
$services = @(
    @{
        Name    = "Query API (port 8000)"
        Dir     = $root
        Command = "uv run uvicorn query.main:app --reload --port 8000"
    },
    @{
        Name    = "Ingestion API (port 8001)"
        Dir     = $root
        Command = "uv run uvicorn ingestion.main:app --reload --port 8001"
    },
    @{
        Name    = "Celery Worker"
        Dir     = $root
        Command = "uv run celery -A ingestion.celery_app worker --loglevel=info --pool=solo"
    },
    @{
        Name    = "Query Frontend (port 5173)"
        Dir     = "$root\query\frontend"
        Command = "npm run dev"
    },
    @{
        Name    = "Ingestion Frontend (port 5174)"
        Dir     = "$root\ingestion\frontend"
        Command = "npm run dev"
    }
)

Write-Host ""
foreach ($svc in $services) {
    $title  = $svc.Name
    $dir    = $svc.Dir
    $cmd    = $svc.Command
    $script = "Set-Location '$dir'; `$host.UI.RawUI.WindowTitle = '$title'; Write-Host '=== $title ===' -ForegroundColor Cyan; $cmd"
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $script
    Write-Host "Started: $title"
}

Write-Host ""
Write-Host "All services running." -ForegroundColor Green
Write-Host ""
Write-Host "  Query frontend     -> http://localhost:5173"
Write-Host "  Ingestion frontend -> http://localhost:5174"
Write-Host "  Query API          -> http://localhost:8000"
Write-Host "  Ingestion API      -> http://localhost:8001"
Write-Host ""
Write-Host "To stop: .\stop-dev.ps1  (stops app windows + Docker infra)"
