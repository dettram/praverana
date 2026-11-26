<#
.SYNOPSIS
Compare the live stand copy with the repository by SHA-256.

.DESCRIPTION
Source of truth is the repository. This script hashes app\*.py, scripts\*.py,
ui\*.html and app\ui\*.html in both trees and prints every difference:
DIFF (content changed), MISSING (absent in the target) and EXTRA
(same pattern in the target, absent in the source).

Exit code 0 - the copy matches, 1 - drift found, 2 - bad source path.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File tools/check-runtime.ps1
powershell -ExecutionPolicy Bypass -File tools/check-runtime.ps1 -Source C:\repo -Target D:\skill
#>
param(
  [string]$Source = "",
  [string]$Target = ""
)

$ErrorActionPreference = "Stop"

$root = if ($Source) { $Source } else { Split-Path -Parent $PSScriptRoot }
$SkillDir = if ($Target) { $Target } else { Join-Path $env:USERPROFILE ".config\opencode\skill\stroy-calc-audit" }

$root = [System.IO.Path]::GetFullPath($root)
$SkillDir = [System.IO.Path]::GetFullPath($SkillDir)

if (-not (Test-Path -LiteralPath $root -PathType Container)) {
  Write-Host "ERROR: source not found: $root"
  exit 2
}

if (-not (Test-Path -LiteralPath $SkillDir -PathType Container)) {
  Write-Host "ERROR: target not found: $SkillDir"
  Write-Host "Run tools/sync-runtime.ps1 to create the runtime copy."
  exit 1
}

$Patterns = @("app\*.py", "scripts\*.py", "ui\*.html", "app\ui\*.html")

function Get-RelativeFiles([string]$base, [string]$pattern) {
  $mask = Join-Path $base $pattern
  Get-ChildItem -Path $mask -File -ErrorAction SilentlyContinue | ForEach-Object {
    $_.FullName.Substring($base.Length + 1)
  }
}

$sourceSet = @{}
foreach ($pattern in $Patterns) {
  foreach ($rel in (Get-RelativeFiles $root $pattern)) {
    $sourceSet[$rel] = Join-Path $root $rel
  }
}

$diffs = @()
$missing = @()
$extras = @()
$same = 0

foreach ($rel in ($sourceSet.Keys | Sort-Object)) {
  $srcPath = $sourceSet[$rel]
  $dstPath = Join-Path $SkillDir $rel
  if (-not (Test-Path -LiteralPath $dstPath -PathType Leaf)) {
    $missing += $rel
    continue
  }
  $srcHash = (Get-FileHash -LiteralPath $srcPath -Algorithm SHA256).Hash
  $dstHash = (Get-FileHash -LiteralPath $dstPath -Algorithm SHA256).Hash
  if ($srcHash -eq $dstHash) {
    $same++
  }
  else {
    $diffs += $rel
  }
}

foreach ($pattern in $Patterns) {
  foreach ($rel in (Get-RelativeFiles $SkillDir $pattern)) {
    if (-not $sourceSet.ContainsKey($rel)) { $extras += $rel }
  }
}

foreach ($rel in ($diffs | Sort-Object)) { Write-Host "DIFF    $rel" }
foreach ($rel in ($missing | Sort-Object)) { Write-Host "MISSING $rel" }
foreach ($rel in ($extras | Sort-Object)) { Write-Host "EXTRA   $rel" }

$problems = $diffs.Count + $missing.Count + $extras.Count

if ($problems -eq 0) {
  Write-Host "OK: $same file(s) match $SkillDir"
  exit 0
}

Write-Host ""
Write-Host ("FAIL: {0} changed, {1} missing, {2} extra (matched {3})" -f $diffs.Count, $missing.Count, $extras.Count, $same)
Write-Host "Run tools/sync-runtime.ps1 to refresh the runtime copy, then restart the live stand."
exit 1
