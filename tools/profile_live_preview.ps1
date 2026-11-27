param([switch]$InspectOnly, [int]$Samples = 8)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class PreviewNative {
 [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr context);
 [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
 [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT point);
 [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
 [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr hwnd, ref POINT point);
 [DllImport("user32.dll")] public static extern bool RedrawWindow(IntPtr hwnd, IntPtr rect, IntPtr region, uint flags);
 [DllImport("user32.dll", SetLastError=true)] public static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint msg, UIntPtr wp, IntPtr lp, uint flags, uint timeout, out UIntPtr result);
 [DllImport("dwmapi.dll")] public static extern int DwmFlush();
 public struct POINT { public int X; public int Y; }
}
'@
[PreviewNative]::SetProcessDpiAwarenessContext([IntPtr](-4)) | Out-Null
$target = @(Get-Process python | Where-Object MainWindowTitle -like 'TraceCAM*PCB laser workspace')
if ($target.Count -ne 1) { throw 'Expected exactly one running TraceCAM window' }
$hwnd = $target[0].MainWindowHandle
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
$nodes = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
$checks = @{}
$snapshot = @()
$viewport = $null
$fit = $null
foreach ($node in $nodes) {
 $info = $node.Current
 $state = $null
 if ($info.ControlType -eq [System.Windows.Automation.ControlType]::CheckBox) {
  $pattern = $node.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
  $state = [int]$pattern.Current.ToggleState
  $checks[$info.Name] = @{pattern=$pattern; initial=$state}
 }
 if ($info.ControlType -eq [System.Windows.Automation.ControlType]::Edit) {
  $state = $node.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
 }
 if ($info.AutomationId.EndsWith('.BoardView.GPUViewport')) { $viewport = $info.BoundingRectangle }
 if ($info.Name -eq 'Fit' -and $info.ControlType -eq [System.Windows.Automation.ControlType]::Button) {
  $fit = $node.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
 }
 $snapshot += @{name=$info.Name; type=$info.ControlType.ProgrammaticName; state=$state}
}
if ($null -eq $viewport -or $null -eq $fit) { throw 'Expected native GPU preview and Fit button' }
$outDir = Join-Path $PSScriptRoot '../output/live-preview-profile'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$report = @{process_id=$target[0].Id; viewport=@($viewport.X,$viewport.Y,$viewport.Width,$viewport.Height);
 initial_working_set_bytes=$target[0].WorkingSet64; controls=$snapshot; cases=@();
 method='External synchronous Win32 event + forced repaint + DwmFlush latency. Includes compositor synchronization; not an in-process GPU frame timer.'}
function Save-Report { $report | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath (Join-Path $outDir 'results.json') -Encoding utf8 }
function Capture([string]$name) {
 $r = $root.Current.BoundingRectangle
 $bitmap = New-Object System.Drawing.Bitmap([int]$r.Width,[int]$r.Height)
 $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
 try {
  $graphics.CopyFromScreen([int]$r.X,[int]$r.Y,0,0,$bitmap.Size)
  $bitmap.Save((Join-Path $outDir ($name+'.png')))
 } finally { $graphics.Dispose(); $bitmap.Dispose() }
}
function Send-Preview([uint32]$message, [uint64]$wp, [int]$x, [int]$y) {
 $lp = (($y -band 65535) -shl 16) -bor ($x -band 65535)
 $result = [UIntPtr]::Zero
 if ([PreviewNative]::SendMessageTimeout($hwnd,$message,[UIntPtr]$wp,[IntPtr]$lp,2,15000,[ref]$result) -eq [IntPtr]::Zero) {
  throw "Preview message timed out: $message"
 }
}
function Flush-Preview {
 [PreviewNative]::RedrawWindow($hwnd,[IntPtr]::Zero,[IntPtr]::Zero,0x181) | Out-Null
 [PreviewNative]::DwmFlush() | Out-Null
}
function Move-Cursor([int]$x, [int]$y) {
 [PreviewNative]::SetCursorPos($x,$y) | Out-Null
 Start-Sleep -Milliseconds 5
 Send-Preview 0 0 0 0
}
$originalCursor = New-Object PreviewNative+POINT
[PreviewNative]::GetCursorPos([ref]$originalCursor) | Out-Null
$sx = [int]($viewport.X+$viewport.Width/2)
$sy = [int]($viewport.Y+$viewport.Height/2)
$point = New-Object PreviewNative+POINT
$point.X=$sx; $point.Y=$sy
[PreviewNative]::ScreenToClient($hwnd,[ref]$point) | Out-Null
function Wheel([int]$delta) { Send-Preview 0x20A ([uint64](($delta -band 65535) -shl 16)) $sx $sy }
function Layers([string[]]$names) {
 foreach ($name in $checks.Keys) {
  $wanted = [int]($names -contains $name)
  if ([int]$checks[$name].pattern.Current.ToggleState -ne $wanted) { $checks[$name].pattern.Toggle() }
 }
 Flush-Preview
}
function Measure-Case([string]$name, [scriptblock]$action) {
 $values = @()
 $before = (Get-Process -Id $target[0].Id).CPU
 for ($i=0; $i -lt $Samples; $i++) {
  $clock = [Diagnostics.Stopwatch]::StartNew()
  & $action $i
  Flush-Preview
  $clock.Stop()
  $values += $clock.Elapsed.TotalMilliseconds
 }
 $sorted = @($values | Sort-Object)
 $row = @{name=$name; samples_ms=$values; median_ms=($sorted[[int][math]::Floor(($Samples-1)/2)]+$sorted[[int][math]::Floor($Samples/2)])/2;
          max_ms=$sorted[-1]; cpu_seconds=(Get-Process -Id $target[0].Id).CPU-$before}
 $report.cases += $row
 Save-Report
 Write-Output ($row | ConvertTo-Json -Compress)
}
[PreviewNative]::SetForegroundWindow($hwnd) | Out-Null
Start-Sleep -Milliseconds 300
Capture 'initial'
Save-Report
if ($InspectOnly) { Write-Output ($report | ConvertTo-Json -Depth 5); exit }
$initialLayers = @($checks.Keys | Where-Object { $checks[$_].initial -eq 1 })
try {
 $fit.Invoke()
 Flush-Preview
 Capture 'fit'
 $steps = 0
 foreach ($zoom in @(0,6,14,22)) {
  while ($steps -lt $zoom) {
   $clock = [Diagnostics.Stopwatch]::StartNew()
   Wheel 120
   Flush-Preview
   $clock.Stop()
   $steps++
   $report.cases += @{name="zoom_transition_$steps"; elapsed_ms=$clock.Elapsed.TotalMilliseconds}
  }
  Capture "zoom-$zoom"
  foreach ($layers in @('original','grid','artwork','exposure')) {
   switch ($layers) {
    'original' { Layers $initialLayers }
    'grid' { Layers @() }
    'artwork' { Layers @('Artwork') }
    'exposure' { Layers @('Exposure') }
   }
   # Reset the view for every case, avoiding cumulative pan/zoom drift.
   $fit.Invoke()
   Flush-Preview
   Move-Cursor $sx $sy
   for ($resetStep=0; $resetStep -lt $zoom; $resetStep++) { Wheel 120; Flush-Preview }
   Start-Sleep -Milliseconds 100
   if ($layers -eq 'original') { Capture "verified-zoom-$zoom" }
   Measure-Case "zoom-$zoom/$layers/hover" {
    param($i)
    Move-Cursor ($sx+($i%2)*35) $sy
   }
   Move-Cursor $sx $sy
   [PreviewNative]::mouse_event(2,0,0,0,[UIntPtr]::Zero)
   Start-Sleep -Milliseconds 50
   try {
    Measure-Case "zoom-$zoom/$layers/drag_update" {
     param($i)
     Move-Cursor ($sx+($i%2)*35) $sy
    }
   } finally {
    Move-Cursor $sx $sy
    [PreviewNative]::mouse_event(4,0,0,0,[UIntPtr]::Zero)
    Start-Sleep -Milliseconds 50
   }
   if ($layers -eq 'original') { Capture "verified-after-pan-$zoom" }
  }
  Layers $initialLayers
 }
} finally {
 Layers $initialLayers
 $fit.Invoke()
 Flush-Preview
 $report.final_working_set_bytes=(Get-Process -Id $target[0].Id).WorkingSet64
 $report.restored_layers=$true
 $report.final_view='Fit'
 Save-Report
 Capture 'final'
 [PreviewNative]::SetCursorPos($originalCursor.X,$originalCursor.Y) | Out-Null
}
