# 代账月结工作台 Windows 一键安装
# 用法（在项目文件夹里，右键「使用 PowerShell 运行」，或在 PowerShell 里执行）：
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# 可选参数：
#   -DataDir "D:\代账数据"   数据目录（数据库、客户资料），默认是项目文件夹下的 data
#   -Port 8790               端口
#   -NoShortcut              不在桌面放图标

param(
    [string]$DataDir = "",
    [int]$Port = 8790,
    [switch]$NoShortcut
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $Root "data" }
$Venv = Join-Path $Root ".venv"
$Py = Join-Path $Venv "Scripts\python.exe"

function Step($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }

function Find-Python {
    $candidates = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($v in @("3.13", "3.12", "3.11", "3.14")) { $candidates += ,@("py", "-$v") }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) { $candidates += ,@("python") }
    foreach ($c in $candidates) {
        try {
            $exe = $c[0]
            $rest = @($c | Select-Object -Skip 1)
            $out = & $exe @rest -c "import sys; print('%d.%d' % sys.version_info[:2]); print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) {
                $ver = [version]$out[0]
                if ($ver -ge [version]"3.11") { return $out[1] }
            }
        } catch { }
    }
    return $null
}

Step "检查 Python"
$Base = Find-Python
if (-not $Base) {
    Write-Host "没有找到 Python 3.11 或更新的版本。" -ForegroundColor Red
    Write-Host "请到 https://www.python.org/downloads/ 下载安装（安装时勾选 Add python.exe to PATH），然后重新运行本脚本。"
    exit 1
}
Write-Host "使用 $Base"

Step "建立运行环境（$Venv）"
if (-not (Test-Path $Py)) {
    & $Base -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw "建立虚拟环境失败" }
}
& $Py -m pip install --disable-pip-version-check -q --upgrade pip
& $Py -m pip install --disable-pip-version-check -q $Root
if ($LASTEXITCODE -ne 0) { throw "安装依赖失败，请检查网络后重试" }

Step "准备数据目录（$DataDir）"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$Cfg = Join-Path $DataDir "config.toml"
if (-not (Test-Path $Cfg)) {
    $text = Get-Content -Raw -Encoding UTF8 (Join-Path $Root "config.example.toml")
    $text = $text -replace "port = 8790", "port = $Port"
    [System.IO.File]::WriteAllText($Cfg, $text, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "已生成配置文件 $Cfg"
} else {
    Write-Host "已有配置文件，保留不动"
}
& $Py -m daizhang --data-dir $DataDir init
if ($LASTEXITCODE -ne 0) { throw "初始化失败" }

if (-not $NoShortcut) {
    Step "在桌面放图标"
    $Desktop = [Environment]::GetFolderPath("Desktop")
    $Lnk = Join-Path $Desktop "代账月结工作台.lnk"
    $Shell = New-Object -ComObject WScript.Shell
    $S = $Shell.CreateShortcut($Lnk)
    $S.TargetPath = $Py
    $S.Arguments = "-m daizhang --data-dir `"$DataDir`" serve --open"
    $S.WorkingDirectory = $DataDir
    $S.WindowStyle = 7
    $S.Description = "代账月结工作台"
    $Ico = Join-Path $Root "scripts\daizhang.ico"
    if (Test-Path $Ico) { $S.IconLocation = $Ico }
    $S.Save()
    Write-Host "已放好：$Lnk"
}

Step "完成"
if ($NoShortcut) {
    Write-Host "启动：powershell -ExecutionPolicy Bypass -File `"$Root\scripts\start.ps1`" -DataDir `"$DataDir`""
} else {
    Write-Host "双击桌面上的「代账月结工作台」启动，浏览器会自动打开 http://127.0.0.1:$Port/"
}
Write-Host "启动后任务栏里会有一个最小化的黑色窗口，那就是服务本身；关掉它服务就停了。"
Write-Host "第一次登录：用户名 admin，初始密码见上面，或数据目录里的「初始管理员密码.txt」。"
Write-Host "想先看看效果，可以在一个新的空数据目录里装演示数据："
Write-Host "  `"$Py`" -m daizhang --data-dir `"$Root\demo-data`" demo"
