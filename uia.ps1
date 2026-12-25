# Reads or clicks controls in one window through Windows UI Automation.
# Approach modelled on Opensky (https://github.com/saadkamal/opensky, MIT, Copyright (c) 2026 Saad Kamal and Opensky contributors).
param([string]$Action = "read", [int64]$Hwnd = 0)
$Target = "$env:ELIX_UIA_TARGET"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, WindowsBase
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class ElixMouse {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint x, uint y, uint d, UIntPtr e);
}
"@
$A = [System.Windows.Automation.AutomationElement]
$h = if ($Hwnd) { [IntPtr]$Hwnd } else { [ElixMouse]::GetForegroundWindow() }
try { $root = $A::FromHandle($h) } catch { "I couldn't read that window, sir."; exit }
$vis = New-Object System.Windows.Automation.PropertyCondition($A::IsOffscreenProperty, $false)
$roles = 'Button','Hyperlink','CheckBox','TabItem','RadioButton','MenuItem','ListItem','Edit','ComboBox','TreeItem'
$rows = New-Object System.Collections.ArrayList
foreach ($e in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $vis)) {
  try {
    $c = $e.Current
    $role = $c.ControlType.ProgrammaticName -replace 'ControlType\.', ''
    if ($roles -contains $role -and $c.Name -and -not $c.IsPassword -and $c.IsEnabled) {
      [void]$rows.Add([pscustomobject]@{ el = $e; name = $c.Name; role = $role; box = $c.BoundingRectangle })
    }
  } catch {}
  if ($rows.Count -ge 150) { break }
}
if ($Action -eq 'read') {
  if ($rows.Count -eq 0) { "I couldn't see any controls in this window. Games usually don't expose them."; exit }
  $rows | ForEach-Object { "$($_.role): $($_.name)" } | Select-Object -Unique
  exit
}
$hit = $rows | Where-Object { $_.name -eq $Target } | Select-Object -First 1
if (-not $hit) {
  $hit = $rows | Where-Object { $_.name.ToLower().Contains($Target.ToLower()) } | Sort-Object { $_.name.Length } | Select-Object -First 1
}
if (-not $hit) { "I couldn't find '$Target' in that window, sir."; exit }
$p = $null
try {
  if ($hit.el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke() }
  elseif ($hit.el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select() }
  elseif ($hit.el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) { $p.Toggle() }
  else {
    if ([ElixMouse]::GetForegroundWindow() -ne $h) { "I couldn't click '$($hit.name)': its window isn't in front, sir."; exit }
    [void][ElixMouse]::SetCursorPos([int]($hit.box.X + $hit.box.Width / 2), [int]($hit.box.Y + $hit.box.Height / 2))
    Start-Sleep -Milliseconds 80
    [ElixMouse]::mouse_event(2, 0, 0, 0, [UIntPtr]::Zero)
    [ElixMouse]::mouse_event(4, 0, 0, 0, [UIntPtr]::Zero)
  }
  "Clicked $($hit.name)."
} catch { "I couldn't click '$($hit.name)', sir." }
