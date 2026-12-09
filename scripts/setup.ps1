# One-time setup on Windows. Run from the project root:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"

Write-Host "1/4 Checking Ollama (free local LLM runtime)..."
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "Ollama is not installed. Install it from https://ollama.com/download then re-run this script." -ForegroundColor Yellow
    exit 1
}
Write-Host "2/4 Pulling free models (about 2.3 GB total)..."
ollama pull llama3.2:3b
ollama pull nomic-embed-text

Write-Host "3/4 Python environment..."
Set-Location ai-service
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item ..\.env.example .env }

Write-Host "4/4 Seeding demo invoices + policy document, then running tests..."
.\.venv\Scripts\python -m app.seed
.\.venv\Scripts\python -m pytest -q
Write-Host "Done. Start everything with scripts\run-dev.ps1" -ForegroundColor Green
