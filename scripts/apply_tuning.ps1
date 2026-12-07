param([switch]$AllCores, [string]$Priority = 'High')

$p = Get-Process victory -ErrorAction SilentlyContinue
if (-not $p) { Write-Host 'game not running'; exit 1 }

# 13600K: logical cores 0-11 = 6 P-cores (+HT), 12-19 = E-cores
$pCores = [int64]0x0FFF
$allMask = [int64]0xFFFFF

try {
  if ($AllCores) { $p.ProcessorAffinity = [IntPtr]$allMask } else { $p.ProcessorAffinity = [IntPtr]$pCores }
  Write-Host ('affinity -> ' + [Convert]::ToString([int64]$p.ProcessorAffinity, 16))
} catch { Write-Host ('affinity failed: ' + $_.Exception.Message) }

try {
  $p.PriorityClass = $Priority
  Write-Host ('priority -> ' + $p.PriorityClass)
} catch { Write-Host ('priority failed: ' + $_.Exception.Message) }

$hot = $p.Threads | Sort-Object TotalProcessorTime -Descending | Select-Object -First 3
$n = 0
foreach ($t in $hot) { try { $t.PriorityLevel = 'TimeCritical'; $n++ } catch {} }
Write-Host ('boosted ' + $n + ' hot threads to TimeCritical')

Add-Type @'
using System;
using System.Runtime.InteropServices;
public class PT {
  [StructLayout(LayoutKind.Sequential)]
  public struct STATE { public uint Version; public uint ControlMask; public uint StateMask; }
  [DllImport("kernel32.dll", SetLastError=true)]
  public static extern bool SetProcessInformation(IntPtr h, int cls, ref STATE s, int size);
}
'@
$st = New-Object PT+STATE
$st.Version = 1
$st.ControlMask = 1
$st.StateMask = 0
$ok = [PT]::SetProcessInformation($p.Handle, 4, [ref]$st, [System.Runtime.InteropServices.Marshal]::SizeOf($st))
Write-Host ('power throttling off: ' + $ok)
