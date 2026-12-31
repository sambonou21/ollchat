# Build OllChat : PyInstaller one-dir + installateur Inno Setup.
# Usage: .\build.ps1 [-SkipInstaller]
param([switch]$SkipInstaller)
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$venvPy = Join-Path $root '.venv\Scripts\python.exe'
if (Test-Path $venvPy) {
    $python = $venvPy
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $python = (Get-Command python).Source
} else {
    throw 'Python introuvable (ni .venv local, ni python dans le PATH)'
}

# Python 3.15 : la roue cryptography (abi3t) importe python3t.dll, fourni par
# abi3t-compat\ a cote de python.exe. PyInstaller ne le collecte pas seul.
$pyBase = (& $python -c "import sys; print(sys.base_prefix)").Trim()
$abi3t = Join-Path $pyBase 'abi3t-compat\python3t.dll'

$pyiArgs = @(
    '--noconfirm', '--clean', '--windowed',
    '--name', 'OllChat',
    '--icon', 'assets\icon.ico',
    '--add-data', 'assets;assets',
    '--paths', '.',
    '--hidden-import', 'relay.server',
    '--collect-submodules', 'websockets',
    '--collect-submodules', 'cryptography',
    '--exclude-module', 'PySide6.QtWebEngineCore',
    '--exclude-module', 'PySide6.QtWebEngineWidgets',
    '--exclude-module', 'PySide6.QtPdf',
    '--exclude-module', 'PySide6.QtQml',
    '--exclude-module', 'PySide6.QtQuick',
    '--exclude-module', 'PySide6.QtMultimedia'
)
if (Test-Path $abi3t) {
    $pyiArgs += @('--add-binary', "$abi3t;.")
}

Remove-Item (Join-Path $root 'OllChat.spec') -ErrorAction SilentlyContinue
Remove-Item (Join-Path $root 'dist\OllChat') -Recurse -Force -ErrorAction SilentlyContinue

& $python -m PyInstaller @pyiArgs main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller a echoue (code $LASTEXITCODE)" }

$exe = Join-Path $root 'dist\OllChat\OllChat.exe'
if (-not (Test-Path $exe)) { throw "Executable introuvable : $exe" }

# Relais auto-hebergeable livre dans le dossier d'installation : sources + Docker.
$relayDst = Join-Path $root 'dist\OllChat\relay'
New-Item -ItemType Directory -Force -Path $relayDst | Out-Null
foreach ($f in @('relay\server.py', 'relay\__init__.py', 'relay\requirements.txt', 'relay\Dockerfile', 'protocol.py', 'crypto_core.py')) {
    $src = Join-Path $root $f
    if (Test-Path $src) {
        Copy-Item $src (Join-Path $relayDst (Split-Path $f -Leaf)) -Force
    }
}
foreach ($f in @('docker-compose.yml', 'docs\HEBERGEMENT.md', 'docs\CGU.md', 'README.md')) {
    $src = Join-Path $root $f
    if (Test-Path $src) {
        $name = if ($f -eq 'docker-compose.yml') { 'docker-compose.yml' } else { 'doc-' + (Split-Path $f -Leaf) }
        Copy-Item $src (Join-Path $relayDst $name) -Force
    }
}

if ($SkipInstaller) {
    Write-Host "OK -> $exe (installateur Inno ignore)"
    exit 0
}

$iscc = Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'
if (-not (Test-Path $iscc)) {
    $found = Get-ChildItem 'C:\Program Files (x86)\Inno Setup*\ISCC.exe' -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { $iscc = $found.FullName }
}
if (-not $iscc -or -not (Test-Path $iscc)) { throw 'ISCC.exe introuvable (Inno Setup 6)' }
& $iscc 'installer.iss'
if ($LASTEXITCODE -ne 0) { throw "ISCC a echoue (code $LASTEXITCODE)" }

$version = (Select-String -Path 'installer.iss' -Pattern '#define MyAppVersion "([^"]+)"').Matches[0].Groups[1].Value
$setup = Join-Path $root "installer\OllChat-Setup-$version.exe"
Write-Host "OK -> $setup"
