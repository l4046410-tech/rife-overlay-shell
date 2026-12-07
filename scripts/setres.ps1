param(
  [Parameter(Mandatory)][string]$ConfigXml,
  [int]$Width = 1920,
  [int]$Height = 1080
)

# 改目标程序配置文件里的分辨率（程序作用域，不动桌面分辨率）
# 用法: .\setres.ps1 -ConfigXml 'C:\path\to\settings.xml' -Width 1920 -Height 1080

$ErrorActionPreference = 'Stop'
if (-not (Test-Path $ConfigXml)) { Write-Host "config not found: $ConfigXml"; exit 1 }

$s = Get-Content $ConfigXml -Raw -Encoding UTF8
$s = [regex]::Replace($s, '(<resolutionFullscreen>\s*<width value=")[^"]*(")', ('${1}' + $Width + '${2}'))
$s = [regex]::Replace($s, '(<resolutionFullscreen>\s*<width value="[^"]*" />\s*<height value=")[^"]*(")', ('${1}' + $Height + '${2}'))
Set-Content $ConfigXml -Value $s -Encoding UTF8 -NoNewline

Write-Host ('resolution set to ' + $Width + 'x' + $Height)
