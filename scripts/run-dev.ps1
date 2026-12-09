# Starts the AI service (port 8000) and the React UI (port 5173) in two windows.
$root = Split-Path -Parent $PSScriptRoot

Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\ai-service'; Get-Content .env | ForEach-Object { if (`$_ -match '^\s*([^#=]+)=([^#]*)') { [Environment]::SetEnvironmentVariable(`$matches[1].Trim(), `$matches[2].Trim()) } }; .\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$root\frontend'; if (-not (Test-Path node_modules)) { npm install }; npm run dev"

Write-Host "AI service: http://localhost:8000/docs   UI: http://localhost:5173"
Write-Host "Optional .NET gateway:  cd gateway-dotnet; dotnet run"
