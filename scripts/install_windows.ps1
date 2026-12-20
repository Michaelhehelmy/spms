<#
One-command Windows installer/bootstrap for SPMS (Super Property Management System, web-only).
- Best-effort installs Python 3.12 and Git via winget if missing
- Idempotent clone/update with optional pinned ref (branch/tag/commit)
- Preserves runtime data (DB/exports/invoices/PM_DATA_DIR)
- Delegates to setup_windows.ps1 for venv/deps/run (Web: --workers 1)

Usage (PowerShell, preferred: download, verify, then run):
  irm https://raw.githubusercontent.com/Michaelhehelmy/spms/main/scripts/install_windows.ps1 -OutFile install_windows.ps1
  Get-FileHash .\install_windows.ps1 -Algorithm SHA256   # compare with the published checksum / release notes
  powershell -ExecutionPolicy Bypass -File .\install_windows.ps1
Note: `irm ... | iex` executes the script immediately with no integrity check; only
use it if you trust the network path and the ref you fetched from.

Examples:
  $env:ACTION='deploy'; $env:MODE='web'; .\install_windows.ps1
  $env:ACTION='deploy'; $env:MODE='web'; $env:HOST='0.0.0.0'; $env:PM_WEB_SECRET_KEY='...'; .\install_windows.ps1
  $env:GIT_REF='v1.2.3'; .\install_windows.ps1
  $env:REPAIR='1'; .\install_windows.ps1  # auto-recover dirty/stuck git checkout (resets local source to origin branch)

Env vars: ACTION, MODE, SKIP_WEB, INSTALL_DIR, REPO_URL, BRANCH, GIT_REF/TAG/COMMIT, HOST, PORT,
          INSTALL_DEV, RUN_TESTS, PYTHON, PM_DATA_DIR, PM_WEB_SECRET_KEY, REPAIR/FORCE_RESET,
          SETUP_SHA256 (optional pin for scripts\setup_windows.ps1 before it is executed)
#>
[CmdletBinding()]
param(
  [string]$Action = $(if ($env:ACTION) { $env:ACTION } else { 'deploy' }),
  [string]$Mode = $(if ($env:MODE) { $env:MODE } else { 'auto' }),
  [string]$SkipWeb = $(if ($env:SKIP_WEB) { $env:SKIP_WEB } else { 'auto' }),
  [string]$InstallDir = $(if ($env:INSTALL_DIR) { $env:INSTALL_DIR } else { (Join-Path $HOME 'spms') }),
  [string]$RepoUrl = $(if ($env:REPO_URL) { $env:REPO_URL } else { 'https://github.com/Michaelhehelmy/spms.git' }),
  [string]$Branch = $(if ($env:BRANCH) { $env:BRANCH } else { 'main' }),
  [string]$GitRef = $(if ($env:GIT_REF) { $env:GIT_REF } elseif ($env:TAG) { $env:TAG } elseif ($env:COMMIT) { $env:COMMIT } elseif ($env:BRANCH) { $env:BRANCH } else { 'main' }),
  [string]$BindHost = $(if ($env:HOST) { $env:HOST } else { '127.0.0.1' }),
  [int]$Port = $(if ($env:PORT) { [int]$env:PORT } else { 8000 }),
  [switch]$Repair = $(if ($env:REPAIR -eq '1' -or $env:FORCE_RESET -eq '1') { $true } else { $false })
)

$ErrorActionPreference = 'Stop'
function Log([string]$m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Warn([string]$m) { Write-Warning $m }
function Have($n) { [bool](Get-Command $n -ErrorAction SilentlyContinue) }

function Refresh-PathEnv {
  try {
    $env:Path = [System.Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [System.Environment]::GetEnvironmentVariable('Path','User') + ';' + $env:Path
  } catch { $null = $_ }
  foreach ($p in @('C:\Program Files\Git\cmd','C:\Program Files\Git\bin')) {
    if ((Test-Path $p) -and ($env:Path -notlike "*$p*")) { $env:Path = "$p;$env:Path" }
  }
  try {
    foreach ($r in @('C:\Program Files','C:\Program Files (x86)',(Join-Path $env:LOCALAPPDATA 'Programs\Python'))) {
      if (Test-Path $r) {
        Get-ChildItem $r -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue | ForEach-Object {
          $env:Path = "$($_.FullName);$($_.FullName)\Scripts;$env:Path"
        }
      }
    }
  } catch { $null = $_ }
}

function Test-PythonCmd([string]$cand) {
  try {
    if ($cand -eq 'py -3') { & py -3 -c "import sys; sys.exit(0)" *> $null; return ($LASTEXITCODE -eq 0) }
    elseif ($cand -eq 'py') { & py -c "import sys; sys.exit(0)" *> $null; return ($LASTEXITCODE -eq 0) }
    elseif (Get-Command $cand -ErrorAction SilentlyContinue) {
      & $cand -c "import sys; sys.exit(0)" *> $null
      if ($LASTEXITCODE -eq 0) { return $true }
      & $cand --version *> $null
      return ($LASTEXITCODE -eq 0)
    }
  } catch { $null = $_ }
  return $false
}
function Has-WorkingPython { return (Test-PythonCmd 'py -3') -or (Test-PythonCmd 'py') -or (Test-PythonCmd 'python') -or (Test-PythonCmd 'python3') }
function Has-Python312 {
  # SPMS lockfiles are cp312-pinned; a newer default Python (3.13+) is NOT a
  # substitute, so winget must install 3.12 alongside it when missing.
  foreach ($cand in @('py -3.12', 'python', 'python3')) {
    try {
      if ($cand -eq 'py -3.12') { & py -3.12 -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)" *> $null; if ($LASTEXITCODE -eq 0) { return $true } }
      elseif (Get-Command $cand -ErrorAction SilentlyContinue) { & $cand -c "import sys; sys.exit(0 if sys.version_info[:2]==(3,12) else 1)" *> $null; if ($LASTEXITCODE -eq 0) { return $true } }
    } catch { $null = $_ }
  }
  return $false
}

function Checkout-RequestedRef {
  param([string]$Dir, [string]$Ref)
  if (-not $Ref) { return }
  try { git -C $Dir fetch --all --tags --prune *> $null } catch { $null = $_ }
  $remoteRef = "refs/remotes/origin/$Ref"
  $hasRemote = $false
  try { git -C $Dir rev-parse --verify --quiet $remoteRef *> $null; if ($LASTEXITCODE -eq 0) { $hasRemote = $true } } catch { $null = $_ }
  if ($hasRemote) {
    git -C $Dir checkout -B $Ref "origin/$Ref" *> $null
    if ($LASTEXITCODE -ne 0) { git -C $Dir checkout $Ref }
  } else {
    git -C $Dir checkout $Ref
  }
  if ($LASTEXITCODE -ne 0) { throw "Failed to checkout ref '$Ref'. Verify branch/tag/commit exists." }
}

try {
  # Legacy mode values mapped to web-only
  if ($Mode -eq 'web' -or $Mode -eq 'both' -or $Mode -eq 'auto' -or -not $Mode) { $Mode = 'web' }

  Log "SPMS Windows bootstrap (web-only, Action=$Action Mode=$Mode Ref=$GitRef InstallDir=$InstallDir)"
  if (($BindHost -eq '0.0.0.0' -or $BindHost -eq '::') -and -not $env:PM_WEB_SECRET_KEY) {
    Warn "Non-local bind requested without PM_WEB_SECRET_KEY. Set a strong random secret for shared/LAN deployments."
  }
  if ($BindHost -eq '0.0.0.0' -or $BindHost -eq '::' -or ($BindHost -ne '127.0.0.1' -and $BindHost -ne 'localhost' -and $BindHost -ne '::1')) {
    Warn "Use HTTPS via a reverse proxy (Caddy/Nginx) or VPN for shared/network deployments. SQLite web mode requires --workers 1."
  }

  Refresh-PathEnv
  if (-not (Have winget)) {
    Warn "winget (App Installer) not found. Install Python 3.10+ and Git manually, then run setup_windows.ps1."
  } else {
    if (-not (Has-Python312)) {
      Log "Installing Python 3.12 via winget (best-effort; coexists with any newer Python)..."
      try { winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements --silent } catch { winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements }
      Refresh-PathEnv
      if (-not (Has-WorkingPython)) {
        Warn "Python still not detected in this session (or Store alias may be active). Disable python.exe/python3.exe App Execution Aliases or reopen PowerShell after install."
      }
    }
    if (-not (Have git)) {
      Log "Installing Git via winget (best-effort)..."
      try { winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements --silent } catch { winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements }
      Refresh-PathEnv
    }
  }

  if (-not (Have git)) { throw "Git is not available. Install Git for Windows, reopen PowerShell, and re-run." }
  if (Test-Path (Join-Path $InstallDir '.git')) {
    Log "Updating repo in $InstallDir (data-preserving)"
    if (Test-Path (Join-Path $InstallDir '.git\index.lock')) {
      Warn "Found stale .git\index.lock; removing it (if another git process is running, stop it and retry)."
      try { Remove-Item (Join-Path $InstallDir '.git\index.lock') -Force -ErrorAction SilentlyContinue } catch { $null = $_ }
    }
    try { git -C $InstallDir merge --abort *> $null } catch { $null = $_ }
    try { git -C $InstallDir rebase --abort *> $null } catch { $null = $_ }
    try { git -C $InstallDir cherry-pick --abort *> $null } catch { $null = $_ }
    try { git -C $InstallDir fetch --all --tags --prune *> $null } catch { Warn "git fetch failed: $($_.Exception.Message)" }
    if ($Repair) {
      Warn "Repair mode: resetting local checkout to origin/$Branch (discards local source changes/untracked files inside repo). Runtime data in PM_DATA_DIR/external data dirs is not removed by git."
      git -C $InstallDir checkout -B $Branch "origin/$Branch"
      if ($LASTEXITCODE -ne 0) { git -C $InstallDir checkout $Branch }
      if ($LASTEXITCODE -ne 0) { throw "Repair checkout failed for branch '$Branch'." }
      git -C $InstallDir reset --hard "origin/$Branch"
      if ($LASTEXITCODE -ne 0) { throw "Repair reset failed." }
      try { git -C $InstallDir clean -fd *> $null } catch { $null = $_ }
      if ($GitRef -and $GitRef -ne $Branch) { Checkout-RequestedRef -Dir $InstallDir -Ref $GitRef }
    } else {
      $dirty = @()
      try { $dirty = @(git -C $InstallDir status --porcelain 2>$null) } catch { $dirty = @() }
      if ($dirty.Count -gt 0) {
        $dCount = @($dirty | Where-Object { $_ -match '^ ?D|^D ' }).Count
        $mCount = @($dirty | Where-Object { $_ -match '^ ?M|^M |^MM' }).Count
        $uCount = @($dirty | Where-Object { $_ -match '^\?\?' }).Count
        $otherCount = [Math]::Max(0, $dirty.Count - $dCount - $mCount - $uCount)
        Warn "Local changes detected in $InstallDir (deleted=$dCount modified=$mCount untracked=$uCount other=$otherCount)."
        try { git -C $InstallDir status --short --branch } catch { $null = $_ }
        $dirty | Select-Object -First 40 | ForEach-Object { Write-Host $_ }
        if ($dirty.Count -gt 40) { Warn "... and $($dirty.Count - 40) more lines omitted" }
        if ($dCount -gt 0 -and $mCount -eq 0 -and $otherCount -eq 0) {
          Warn "Only tracked files are deleted (no local modifications). Safe recovery: git -C `"$InstallDir`" reset --hard HEAD (keeps untracked files)."
        }
        if ($mCount -gt 0 -or $otherCount -gt 0) {
          Warn "Local modifications/conflicts detected. Commit/stash/discard them, or rerun with -Repair / REPAIR=1."
        }
        if ($uCount -gt 0 -and $dCount -eq 0 -and $mCount -eq 0 -and $otherCount -eq 0) {
          Warn "Only untracked files detected. Review then remove with git -C `"$InstallDir`" clean -fd, or rerun with -Repair."
        }
        Warn "REPAIR=1/-Repair will run: git checkout -B $Branch origin/$Branch; git reset --hard origin/$Branch; git clean -fd (discards local source changes and deletes untracked files inside repo; PM_DATA_DIR/external runtime data unaffected)."
        throw "Working tree is not clean. See diagnostics above. Re-run with -Repair (or REPAIR=1) for automatic recovery, or resolve manually."
      }
      if ($GitRef) { Checkout-RequestedRef -Dir $InstallDir -Ref $GitRef }
      elseif ($Branch) { try { git -C $InstallDir checkout $Branch *> $null } catch { $null = $_ } }
      # ff-only only when on a branch
      try {
        git -C $InstallDir symbolic-ref -q HEAD *> $null
        if ($LASTEXITCODE -eq 0) {
          git -C $InstallDir pull --ff-only
          if ($LASTEXITCODE -ne 0) { throw "git pull --ff-only failed (diverged or remote issue). Re-run with -Repair (or REPAIR=1) or resolve manually." }
        }
      } catch {
        throw $_.Exception.Message
      }
    }
  } else {
    Log "Cloning repo to $InstallDir"
    $parent = Split-Path -Parent $InstallDir
    if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    $cloned = $false
    try { git clone --branch $Branch $RepoUrl $InstallDir; if ($LASTEXITCODE -eq 0) { $cloned = $true } } catch { $null = $_ }
    if (-not $cloned) { git clone $RepoUrl $InstallDir; if ($LASTEXITCODE -ne 0) { throw "git clone failed" } }
    if ($GitRef) { Checkout-RequestedRef -Dir $InstallDir -Ref $GitRef }
  }

  $setup = Join-Path $InstallDir 'scripts\setup_windows.ps1'
  if (-not (Test-Path $setup)) { throw "Setup script not found at $setup" }
  # The setup script comes from the checked-out repo. Optionally verify it
  # against a published SHA256 before executing it.
  if ($env:SETUP_SHA256) {
    $actual = (Get-FileHash -Algorithm SHA256 -Path $setup).Hash.ToLowerInvariant()
    $expected = $env:SETUP_SHA256.ToLowerInvariant()
    if ($actual -ne $expected) {
      throw "setup_windows.ps1 SHA256 mismatch (expected $expected, got $actual); refusing to execute it."
    }
    Log "Verified setup_windows.ps1 SHA256 ($expected)."
  } else {
    Log "No SETUP_SHA256 pin supplied; executing setup_windows.ps1 from the local checkout (verify the checkout/ref)."
  }

  # Preserve runtime data directories (never delete existing contents)
  foreach ($d in @('data','exports','invoices')) {
    $p = Join-Path $InstallDir $d
    if (-not (Test-Path $p)) { New-Item -ItemType Directory -Path $p -Force | Out-Null }
  }

  Log "Running setup script..."
  $env:REPO_URL = $RepoUrl; $env:INSTALL_DIR = $InstallDir; $env:BRANCH = $Branch
  $env:GIT_REF = $GitRef; $env:TAG = ''; $env:COMMIT = ''
  & powershell -NoProfile -ExecutionPolicy Bypass -File $setup -Action $Action -Mode $Mode -SkipWeb $SkipWeb -InstallDir $InstallDir -RepoUrl $RepoUrl -Branch $Branch -GitRef $GitRef -BindHost $BindHost -Port $Port
  $rc = $LASTEXITCODE
  # If setup returned (e.g. ACTION=setup), optionally offer native build/report for maintainers/community.
  $bn = if ($env:BUILD_NATIVE) { $env:BUILD_NATIVE } else { 'ask' }
  $bnScript = Join-Path $InstallDir 'scripts\community_native_build.ps1'
  if (($bn -ne '0') -and (Test-Path $bnScript) -and ($Action -eq 'setup')) {
    $doBuild = $false
    if ($bn -eq '1' -or $bn -match '^(y|yes)$') { $doBuild = $true }
    elseif ($bn -eq 'ask') {
      try {
        $ans = Read-Host 'Build a native app for this OS now and prepare a sanitized report to share with the maintainer? [y/N]'
        if ($ans -match '^(y|yes)$') { $doBuild = $true }
      } catch { $null = $_ }
    }
    if ($doBuild) {
      Log 'Starting community native build (best-effort, may take a while; requires toolchain)...'
      try { & powershell -NoProfile -ExecutionPolicy Bypass -File $bnScript } catch { Warn "Community native build step failed: $($_.Exception.Message)" }
    }
  }
  exit $rc
} catch {
  Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host "If Python/Git were just installed, close & reopen PowerShell and re-run the installer." -ForegroundColor Yellow
  exit 1
}
