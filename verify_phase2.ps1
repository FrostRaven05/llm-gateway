param([string]$PythonPath = $env:PHASE2_PYTHON)
$ErrorActionPreference = 'Stop'
if (-not $PythonPath) { $PythonPath = Join-Path $PSScriptRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path -LiteralPath $PythonPath)) { throw '先创建 .venv 并安装 Python 依赖，或通过 -PythonPath 指定 Python 可执行文件。' }
$nodeDirectory = Split-Path (Get-Command node -ErrorAction Stop).Source -Parent
$npmCommand = Join-Path $nodeDirectory 'npm.cmd'
if (-not (Test-Path -LiteralPath $npmCommand)) { $npmCommand = (Get-Command npm.cmd -ErrorAction Stop).Source }
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot 'pi-agent\node_modules'))) { throw '请先在 pi-agent 目录执行 npm ci。' }
Push-Location $PSScriptRoot
try {
    & $PythonPath -m pytest -q -p no:cacheprovider
    if ($LASTEXITCODE -ne 0) { throw 'Python tests failed' }
    & $npmCommand --prefix pi-agent run check
    if ($LASTEXITCODE -ne 0) { throw 'TypeScript check failed' }
    & $npmCommand --prefix pi-agent test
    if ($LASTEXITCODE -ne 0) { throw 'Pi/Runtime tests failed' }
    $env:PHASE2_PYTHON = $PythonPath
    & $npmCommand --prefix pi-agent run demo
    if ($LASTEXITCODE -ne 0) { throw 'End-to-end demo failed' }
    Write-Host 'Phase two verification passed.'
} finally { Pop-Location }
