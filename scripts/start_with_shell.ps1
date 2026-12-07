param(
  [string]$GameBat = '',
  [int]$Mult = 3,
  [int]$OutW = 2560,
  [int]$OutH = 1440,
  [switch]$NoSR,
  [switch]$NoShell
)

<#
  五步编排：
    1) 改游戏内配置里的分辨率（程序作用域，不动桌面）
    2) 启动游戏
    3) 等游戏窗口出现（最小化会自动还原）
    4) CPU 调优（P-core 绑核 / 优先级 / 关节流）
    5) 挂插帧 + 超分壳（OpenGL 呈现，最快路径）

  用法：
    .\start_with_shell.ps1 -GameBat .\play_template.bat
    .\start_with_shell.ps1 -GameBat .\play_template.bat -OutW 1920 -OutH 1080
#>

$ErrorActionPreference = 'Continue'
$py = $env:SHELL_PYTHON
if (-not $py) { $py = 'python' }        # 改成带 torch 的解释器路径
$shell  = Join-Path $PSScriptRoot '..\shell\frame_shell_fast.py'
$tuning = Join-Path $PSScriptRoot 'apply_tuning.ps1'
$setres = Join-Path $PSScriptRoot 'setres.ps1'

if (-not $GameBat) { Write-Host 'need -GameBat <path to your launcher bat>'; exit 1 }
$GameBat = (Resolve-Path $GameBat).Path

Write-Host "=== 1) game settings -> ${OutW}x${OutH} (program scope only) ==="
if ($env:SHELL_GAME_CONFIG) {
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $setres -ConfigXml $env:SHELL_GAME_CONFIG -Width $OutW -Height $OutH | Out-Null
}

Write-Host '=== 2) start game ==='
Start-Process -FilePath $GameBat -WindowStyle Minimized

Write-Host '=== 3) wait for game window ==='
$deadline = (Get-Date).AddMinutes(8)
$hwnd = [IntPtr]::Zero
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 3
  $p = Get-Process victory -ErrorAction SilentlyContinue
  if ($p -and $p.MainWindowHandle -ne 0) { $hwnd = $p.MainWindowHandle; break }
}
if ($hwnd -eq [IntPtr]::Zero) { Write-Host 'No game window, abort'; exit 1 }
Write-Host "game hwnd=$hwnd"

Write-Host '=== 4) CPU tuning ==='
for ($i = 0; $i -lt 8; $i++) {
  Start-Sleep -Seconds 5
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $tuning | Out-Null
}
Write-Host 'tuning applied'

if ($NoShell) { Write-Host '(shell skipped)'; exit 0 }

Write-Host "=== 5) interpolation + SR overlay (${Mult}x, ${OutW}x${OutH}, OpenGL) ==="
$a = @($shell, '--overlay', '--gl', '--fp16', '--mult', $Mult, '--cap', 60,
       '--flow-scale', '0.5', '--out-w', $OutW, '--out-h', $OutH)
if ($NoSR) { $a += @('--sharpen', '0.2') } else { $a += @('--sr', '--rcas', '0.6') }
Start-Process -FilePath $py -ArgumentList $a
