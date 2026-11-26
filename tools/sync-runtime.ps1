<#
.SYNOPSIS
Copy the live stand from the repository into the runtime skill folder.

.DESCRIPTION
Source of truth is the repository. The live stand runs from
$env:USERPROFILE\.config\opencode\skill\stroy-calc-audit, which is only a copy,
so refresh it after every change in app/, scripts/, data/ or ui/.

Copied folders: app, scripts, data, ui.
Never copied: __pycache__, *.pyc, corpus, <dir>/assets/fonts,
              plus SKILL.md, references, docs, tests, tools (not synced at all).

Without -Force extra files already present in the target are kept.
With -Force they are removed, which is what you want after a rename.
The server does not reload by itself: restart it after syncing.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File tools/sync-runtime.ps1
powershell -ExecutionPolicy Bypass -File tools/sync-runtime.ps1 -Source C:\repo -Target D:\skill -Force
#>
param(
  [string]$Source = "",
  [string]$Target = "",
  [switch]$Force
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

$created = $false
if (-not (Test-Path -LiteralPath $SkillDir -PathType Container)) {
  Write-Host "WARNING: target does not exist: $SkillDir"
  Write-Host "         creating it now; make sure this is the folder the live stand runs from"
  New-Item -ItemType Directory -Force -Path $SkillDir | Out-Null
  $created = $true
}

$Folders = @("app", "scripts", "data", "ui")

function Test-Skipped([string]$rel) {
  if ($rel -match '(^|\\)__pycache__(\\|$)') { return $true }
  if ($rel -match '(^|\\)corpus(\\|$)') { return $true }
  if ($rel -match '(^|\\)assets\\fonts(\\|$)') { return $true }
  if ($rel -like '*.pyc') { return $true }
  return $false
}

$sourceFiles = @{}
foreach ($folder in $Folders) {
  $srcDir = Join-Path $root $folder
  if (-not (Test-Path -LiteralPath $srcDir -PathType Container)) { continue }
  Get-ChildItem -LiteralPath $srcDir -Recurse -File | ForEach-Object {
    $rel = $_.FullName.Substring($root.Length + 1)
    if (Test-Skipped $rel) { return }
    $sourceFiles[$rel] = $_.FullName
  }
}

$changed = @()
$added = @()
$same = 0

foreach ($rel in ($sourceFiles.Keys | Sort-Object)) {
  $srcPath = $sourceFiles[$rel]
  $dstPath = Join-Path $SkillDir $rel

  if (Test-Path -LiteralPath $dstPath -PathType Leaf) {
    $srcHash = (Get-FileHash -LiteralPath $srcPath -Algorithm SHA256).Hash
    $dstHash = (Get-FileHash -LiteralPath $dstPath -Algorithm SHA256).Hash
    if ($srcHash -eq $dstHash) {
      $same++
      continue
    }
    $changed += $rel
  }
  else {
    $added += $rel
  }

  $parent = Split-Path -Parent $dstPath
  if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
  }
  Copy-Item -LiteralPath $srcPath -Destination $dstPath -Force
}

$removed = @()
if ($Force) {
  foreach ($folder in $Folders) {
    $dstDir = Join-Path $SkillDir $folder
    if (-not (Test-Path -LiteralPath $dstDir -PathType Container)) { continue }
    Get-ChildItem -LiteralPath $dstDir -Recurse -File | ForEach-Object {
      $rel = $_.FullName.Substring($SkillDir.Length + 1)
      if (Test-Skipped $rel) { return }
      if ($sourceFiles.ContainsKey($rel)) { return }
      Remove-Item -LiteralPath $_.FullName -Force
      $script:removed += $rel
    }
  }
}

foreach ($rel in $changed) { Write-Host "M $rel" }
foreach ($rel in $added) { Write-Host "A $rel" }
foreach ($rel in $removed) { Write-Host "D $rel" }

Write-Host ""
Write-Host ("changed {0}, added {1}, unchanged {2}, removed {3}" -f $changed.Count, $added.Count, $same, $removed.Count)

if (($changed.Count + $added.Count) -eq 0) {
  Write-Host "Runtime copy is up to date: $SkillDir"
}
else {
  Write-Host "Copied $($changed.Count) changed and $($added.Count) new file(s) to $SkillDir"
}

if ((-not $Force) -and (-not $created)) {
  Write-Host "Extra files in the target were kept (use -Force to remove them)."
}
Write-Host "Restart the live stand so the server picks up the new code."
