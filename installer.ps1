# Installation de la boucle de révision Word ↔ reMarkable (Windows 11). Dans ce dossier :
#   powershell -ExecutionPolicy Bypass -File .\installer.ps1
# 1. environnement Python (.venv) + dépendances   2. fichier .env   3. raccourcis (bureau, menu, ouverture de session)   4. tests
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Set-Location $root

Write-Host "1/4 Environnement Python..." -ForegroundColor Cyan
$py = $null
foreach ($v in @("3.12", "3.13", "3.11")) { try { & py "-$v" --version *> $null; if ($LASTEXITCODE -eq 0) { $py = $v; break } } catch {} }
if (-not $py) { throw "Python 3.11+ introuvable. Installez-le : winget install Python.Python.3.12" }
if (-not (Test-Path ".venv\Scripts\python.exe")) { & py "-$py" -m venv .venv }
& .venv\Scripts\python.exe -m pip install --upgrade pip --quiet
& .venv\Scripts\python.exe -m pip install -r requirements.txt --quiet
if ($LASTEXITCODE -ne 0) { throw "Installation des dépendances impossible" }

Write-Host "2/4 Fichier .env..." -ForegroundColor Cyan
if (-not (Test-Path ".env")) {
  Copy-Item "config\.env.example" ".env"
  $key = Read-Host "Clé API Claude (sk-ant-...) — Entrée pour utiliser votre forfait Claude par Claude Code"
  if ($key) { (Get-Content ".env" -Encoding UTF8) -replace '^ANTHROPIC_API_KEY=.*', "ANTHROPIC_API_KEY=$key" | Set-Content ".env" -Encoding UTF8 }
  $inbox = Read-Host "Chemin COMPLET du dossier OneDrive des retours (le vôtre, il doit exister) — Entrée pour plus tard"
  if ($inbox -and -not (Test-Path $inbox)) { Write-Host "   Dossier introuvable : laissé vide, à corriger dans .env." -ForegroundColor Yellow; $inbox = "" }
  if ($inbox) { (Get-Content ".env" -Encoding UTF8) -replace '^INBOX_DIR=.*', "INBOX_DIR=$inbox" | Set-Content ".env" -Encoding UTF8 }
} else { Write-Host "   .env existe déjà : inchangé." }

Write-Host "3/4 Raccourcis..." -ForegroundColor Cyan
& powershell -ExecutionPolicy Bypass -File .\creer_raccourci.ps1 -Bureau -Demarrer -Ouverture

Write-Host "4/4 Vérifications..." -ForegroundColor Cyan
& .venv\Scripts\python.exe -m pytest -q tests
try { $w = New-Object -ComObject Word.Application; Write-Host "   Word trouvé : export PDF fidèle." -ForegroundColor Green; if ($w.Documents.Count -eq 0) { $w.Quit() } }
catch { Write-Host "   Word introuvable : installez-le, ou LibreOffice (PDF_ENGINE=libreoffice dans .env)." -ForegroundColor Yellow }
$cc = & .venv\Scripts\python.exe -c "from app.llm.claude_code import find_claude; print(find_claude() or '')"
if ($cc) { Write-Host "   Claude Code trouvé : $cc (connectez-le une fois : claude, puis /login)." -ForegroundColor Green }
else { Write-Host "   Claude Code introuvable : installez-le (https://claude.com/product/claude-code) ou mettez une clé API dans .env." -ForegroundColor Yellow }

Write-Host ""
Write-Host "Terminé. Double-cliquez « Révision reMarkable », jumelez la tablette, puis déposez un Word dans le dossier documents." -ForegroundColor Green
