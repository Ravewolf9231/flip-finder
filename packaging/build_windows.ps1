# Build Flip Finder for Windows. Run from the repository root in PowerShell:
#   powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
# Needs Python 3.11+ from python.org (check "Add python.exe to PATH" when installing).
$ErrorActionPreference = "Stop"

python -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -e ".[dev,build]"

.\.venv\Scripts\python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed; not building." }

.\.venv\Scripts\pyinstaller --noconfirm --clean packaging\flipfinder.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

Compress-Archive -Path dist\FlipFinder -DestinationPath dist\FlipFinder-windows.zip -Force
Write-Host ""
Write-Host "Done. Run dist\FlipFinder\FlipFinder.exe, or share dist\FlipFinder-windows.zip."
