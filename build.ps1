# Build FigureTagger.exe with PyInstaller.
#
#   .\build.ps1           -> dist\FigureTagger.exe          (single file)
#   .\build.ps1 -Folder   -> dist\FigureTagger\FigureTagger.exe (folder; starts faster,
#                            fewer antivirus false positives)
param([switch]$Folder)

# Native tools write progress to stderr; judge them by exit code, not by output.
$ErrorActionPreference = 'Continue'
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { py -m venv .venv }
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -q --disable-pip-version-check -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed ($LASTEXITCODE)" }

$mode = if ($Folder) { '--onedir' } else { '--onefile' }
& $py -m PyInstaller --noconfirm --clean $mode --windowed `
    --name FigureTagger `
    --add-data 'static;static' `
    --exclude-module tkinter `
    server.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed ($LASTEXITCODE)" }

$exe = if ($Folder) { 'dist\FigureTagger\FigureTagger.exe' } else { 'dist\FigureTagger.exe' }
Write-Host "Built $exe ($([math]::Round((Get-Item $exe).Length / 1MB, 1)) MB)"
