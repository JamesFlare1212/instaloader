$ErrorActionPreference = 'Stop'
$lab = Join-Path $HOME '.instaloader-camoufox'
$python = Join-Path $lab 'venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    python -m venv (Join-Path $lab 'venv')
    if ($LASTEXITCODE) { throw 'venv creation failed' }
}
& $python -m pip install 'camoufox==0.5.9' 'playwright==1.62.0'
if ($LASTEXITCODE) { throw 'pip failed' }
& $python -m camoufox fetch
if ($LASTEXITCODE) { throw 'Camoufox installation failed' }
