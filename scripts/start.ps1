# 代账月结工作台 启动（不用桌面图标时）
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 [-DataDir 路径]

param([string]$DataDir = "")

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $Root "data" }
$Py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    Write-Host "还没安装，请先运行 scripts\install.ps1" -ForegroundColor Red
    exit 1
}
& $Py -m daizhang --data-dir $DataDir serve --open
