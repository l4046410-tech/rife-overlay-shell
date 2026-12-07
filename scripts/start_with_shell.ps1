param(
  [string]$GameBat = '',
  [int]$Mult = 3,
  [double]$Cap = 60,
  [int]$OutW = 1920,
  [int]$OutH = 1080,
  [switch]$SR,
  [switch]$NoShell
)

<#
  五步编排：
    1) 改游戏内配置里的分辨率（程序作用域，不动桌面）
    2) 启动游戏
    3) 等游戏窗口出现
    4) CPU 调优（P-core 绑核 / 优先级 / 关节流）
    5) 挂插帧壳

  用法：
    .\start_with_shell.ps1 -GameBat .\play_template.bat
    .\start_with_shell.ps1 -GameBat .\play_template.bat -Mult 5 -SR
#>

$ErrorActionPreference = 'Continue'
$py = 'python'                                  # 指向带 torch 的解释器
$shell = Join-Path $PSScriptRoot '..\shell\frame_shell_fast.py'
$tuning = Join-Path $PSScriptRoot 'apply_tuning.ps1'
$setres = Join-Path $PSScriptRoot 'setres.ps1'

if (-not $GameBat) { Write-Host 'need -GameBat <path to your launcher bat>'; exit 1 }
$GameBat = (Resolve-Path $GameBat).Path

Write-Host '=== 1) game settings -> ' + $OutW + 'x' + $OutH + ' (program scope only) ==='
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $setres -Width $OutW -Height $OutH | Out-Null

Write-Host '=== 2) start game ==='
Start-Process -FilePath $GameBat -WindowStyle Minimized

Write-Host '=== 3) wait for game window ==='
$deadline = (Get-Date).AddMinutes(6)
$hwnd = [IntPtr]::Zero
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 3
  $p = Get-Process victory -ErrorAction SilentlyContinue
  if ($p -and $p.MainWindowHandle -ne 0) { $hwnd = $p.MainWindowHandle; break }
}
if ($hwnd -eq [IntPtr]::Zero) { Write-Host 'No game window, abort'; exit 1 }
Write-Host ('game hwnd=' + $hwnd)

Write-Host '=== 4) CPU tuning ==='
for ($i = 0; $i -lt 8; $i++) {
  Start-Sleep -Seconds 5
  & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $tuning | Out-Null
}
Write-Host 'tuning applied'

if ($NoShell) { Write-Host '(shell skipped)'; exit 0 }

Write-Host ('=== 5) interpolation overlay (' + $Mult + 'x, cap ' + $Cap + ') ===')
$args = @($shell, '--overlay', '--mult', $Mult, '--cap', $Cap,
          '--out-w', $OutW, '--out-h', $OutH, '--flow-scale', '0.5')
if ($SR) { $args += @('--sr', '--rcas', '0.6') } else { $args += @('--sharpen', '0.2') }
Start-Process -FilePath $py -ArgumentList $args
