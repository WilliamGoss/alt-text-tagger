# Build a portable Figure Tagger folder that runs on PCs with Smart App Control.
#
#   .\build_portable.ps1   -> dist\FigureTagger\  and  dist\FigureTagger.zip
#
# No unsigned programs are included: the app runs on the official Windows
# "embeddable" Python from python.org, whose programs are signed by the
# Python Software Foundation, so Smart App Control and SmartScreen trust them.
# The app itself is plain Python + HTML/JS files, started by a small launcher.

# Native tools write progress to stderr; judge them by exit code, not by output.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (-not (Test-Path .venv)) { py -m venv .venv }
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -q --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed ($LASTEXITCODE)" }

# The embeddable Python matches the venv's version, so what was tested is what ships.
$ver = (& $py -c "import platform; print(platform.python_version())").Trim()
$tag = (& $py -c "import sys; print(f'{sys.version_info[0]}{sys.version_info[1]}')").Trim()
$zipName = "python-$ver-embed-amd64.zip"
$cache = "build\$zipName"
if (-not (Test-Path $cache)) {
    New-Item -ItemType Directory -Force build | Out-Null
    Write-Host "Downloading $zipName from python.org..."
    Invoke-WebRequest "https://www.python.org/ftp/python/$ver/$zipName" -OutFile $cache -UseBasicParsing
}

$out = 'dist\FigureTagger'
if (Test-Path $out) { Remove-Item -Recurse -Force $out }
New-Item -ItemType Directory -Force "$out\python", "$out\app" | Out-Null
Expand-Archive $cache "$out\python"

# Refuse to ship a Python whose programs aren't validly signed by the PSF.
foreach ($f in 'python.exe', 'pythonw.exe', "python$tag.dll") {
    $sig = Get-AuthenticodeSignature "$out\python\$f"
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
        throw "$f is not validly signed by the Python Software Foundation ($($sig.Status))"
    }
}

# App code and the bundled pdf.js.
Copy-Item server.py, tagger.py "$out\app"
Copy-Item static "$out\app\static" -Recurse
Remove-Item -Recurse -Force "$out\app\static\samples" -ErrorAction SilentlyContinue

# pypdf (pure Python) as one zip next to Python's own python3XX.zip. Its
# package folders are deep, and Windows' 260-character path limit breaks
# extraction when users unzip into an already long folder.
$sitePackages = (& $py -c "import pypdf, os; print(os.path.dirname(os.path.dirname(pypdf.__file__)))").Trim()
$stage = 'build\pypdf-stage'
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory $stage | Out-Null
Copy-Item "$sitePackages\pypdf" "$stage\pypdf" -Recurse
Get-ChildItem $stage -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
# Python's zipfile writes the forward-slash names zipimport needs (PowerShell 5.1's Compress-Archive doesn't).
& $py -m zipfile -c "$out\python\pypdf.zip" "$stage\pypdf"
if ($LASTEXITCODE -ne 0) { throw "zipping pypdf failed ($LASTEXITCODE)" }
Remove-Item -Recurse -Force $stage
Get-ChildItem $out -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force

# The ._pth file fixes the embeddable Python's import path: add pypdf and the app folder.
$pth = "$out\python\python$tag._pth"
(Get-Content $pth) + 'pypdf.zip' + '..\app' | Set-Content $pth -Encoding ascii

# Launcher: starts the signed pythonw.exe (no console window) and exits.
@'
@echo off
start "" "%~dp0python\pythonw.exe" "%~dp0app\server.py" --exit-when-idle %*
'@ | Set-Content "$out\Figure Tagger.cmd" -Encoding ascii

@'
Figure Tagger
=============

Double-click "Figure Tagger.cmd". The app opens in your web browser.
It runs only on this computer: PDFs are never uploaded anywhere.
It closes by itself about 10 seconds after you close its browser tab.

Keep this folder together: the launcher needs the "python" and "app" folders.
No installation is needed, and nothing is written outside this folder
except the PDFs you save.
'@ | Set-Content "$out\README.txt" -Encoding utf8

# Contents at the zip's root: Windows' "Extract All" already makes a
# FigureTagger folder, so this avoids FigureTagger\FigureTagger\...
$zip = 'dist\FigureTagger.zip'
Remove-Item $zip, 'dist\FigureTagger-portable.zip' -ErrorAction SilentlyContinue
$items = Get-ChildItem $out | ForEach-Object { $_.FullName }
& $py -m zipfile -c $zip @items
if ($LASTEXITCODE -ne 0) { throw "zipping failed ($LASTEXITCODE)" }
$mb = [math]::Round((Get-Item $zip).Length / 1MB, 1)
Write-Host "Built $out and $zip ($mb MB)"
