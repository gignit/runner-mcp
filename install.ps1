# runner-mcp installer for Windows 10/11 (Windows PowerShell 5.1 or PowerShell 7).
#
# Install or upgrade:
#
#     irm https://github.com/gignit/runner-mcp/releases/latest/download/install.ps1 | iex
#
# Uninstall (a dry run; add -Yes to remove):
#
#     & ([scriptblock]::Create((irm https://github.com/gignit/runner-mcp/releases/latest/download/install.ps1))) -Uninstall
#
# What it does (the Windows counterpart of install.sh):
#   1. Detects the architecture and downloads runner-mcp-<version>-windows-<arch>.zip
#      from GitHub Releases (SHA-256 checked against SHA256SUMS), or uses a local
#      artifact dir when RUNNER_MCP_DIST is set (how build.ps1 -Install tests it).
#   2. Installs the payload into ~\.local\share\runner-mcp (XDG_DATA_HOME\runner-mcp
#      when that is set) -- the same layout as macOS/Linux, and deliberately not
#      %LOCALAPPDATA%: the Microsoft Store Python virtualizes AppData and would not
#      see files put there. Unmarked installations are retained beside the new installation.
#   3. Records the verified Python 3 in python.path (python3 on Windows is often the
#      Microsoft Store stub) and puts runner-cli.exe + runnerlog.cmd in ~\.local\bin
#      (where Claude Code's own Windows installer puts claude.exe), adding it to the
#      user PATH if it is not there.
#   4. Registers the MCP server with the agents it finds (Claude Code, Codex, Copilot,
#      opencode, Grok, VS Code / VS Code Insiders / Cursor): add if missing, repair
#      if the registered server script no longer exists, otherwise leave it alone.
#      Both installers use core/register.py to manage registrations.
#
# Environment overrides: RUNNER_MCP_VERSION, RUNNER_MCP_DIST, XDG_DATA_HOME,
# RUNNER_MCP_NO_REGISTER (skip agent registration).

param(
    [switch]$Uninstall,
    [switch]$Yes,
    [string]$Version = $(if ($env:RUNNER_MCP_VERSION) { $env:RUNNER_MCP_VERSION } else { "1.5.0" }),
    [string]$Dist = $env:RUNNER_MCP_DIST,
    [string]$Prefix = $(if ($null -ne $env:RUNNER_MCP_PREFIX) { $env:RUNNER_MCP_PREFIX } else { "runner" }),
    [switch]$NoRegister
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest is 10x slower with the progress bar

$Repo = "gignit/runner-mcp"
$Tool = "runner-mcp"

function Step($m) { Write-Host "> $m" }
function Ok($m)   { Write-Host "+ $m" -ForegroundColor Green }
function Info($m) { Write-Host "  $m" }
function Warn($m) { Write-Host "! $m" -ForegroundColor Yellow }
function Die($m)  { Write-Host "x $m" -ForegroundColor Red; throw $m }

function Have($name) { [bool](Get-Command $name -ErrorAction SilentlyContinue) }

# --- Paths -------------------------------------------------------------------
$DataHome = if ($env:XDG_DATA_HOME) { $env:XDG_DATA_HOME } else { Join-Path $HOME ".local\share" }
if ($Prefix -cnotmatch '\A[a-z][a-z0-9]{0,19}\z') { Die "invalid Runner prefix" }
$CliName = "$Prefix-cli.exe"
$LogName = "${Prefix}log.cmd"
$InstallDir = Join-Path $DataHome "$Prefix-mcp"
$PayloadBin = Join-Path $InstallDir "bin"
$BinDir = Join-Path $HOME ".local\bin"
$PathMarker = Join-Path $InstallDir "added-to-path"

# --- Platform ----------------------------------------------------------------
function Get-Platform {
    $arch = $env:PROCESSOR_ARCHITEW6432
    if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
    switch ($arch) {
        "AMD64" { return "windows-amd64" }
        "ARM64" { return "windows-arm64" }
        default { Die "unsupported architecture: $arch (supported: AMD64, ARM64)" }
    }
}

# --- Dependencies ------------------------------------------------------------
# A real Python 3: run each candidate and ask it for its own path. The Store
# stub (WindowsApps\python.exe without Python installed) prints nothing.
function Find-Python {
    $cands = @()
    if ($env:RUNNER_PYTHON) { $cands += , @($env:RUNNER_PYTHON) }
    # A new shell may not have the override used for the first install.
    # Recheck this instance's interpreter before searching PATH.
    $record = Join-Path $InstallDir "python.path"
    if (Test-Path -LiteralPath (Join-Path $InstallDir ".runner-payload") -PathType Leaf) {
        $saved = [string](Get-Content -LiteralPath $record -Raw -Encoding UTF8 -ErrorAction SilentlyContinue)
        $saved = $saved.Trim()
        if ([IO.Path]::IsPathRooted($saved) -and (Test-Path -LiteralPath $saved -PathType Leaf)) {
            $cands += , @($saved)
        }
    }
    $cands += , @("python3"); $cands += , @("python"); $cands += , @("py", "-3")
    foreach ($c in $cands) {
        if (-not (Have $c[0])) { continue }
        try {
            $rest = @($c | Select-Object -Skip 1)
            $out = & $c[0] @rest -c "import sys, sqlite3; sys.version_info >= (3,10) or sys.exit(1); print(sys.version_info[0], sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -match '^3 (.+)$') { return $Matches[1].Trim() }
        } catch { }
    }
    return $null
}

function Find-GitBash {
    $cands = @()
    foreach ($v in @($env:RUNNER_GIT_BASH, $env:CLAUDE_CODE_GIT_BASH_PATH)) { if ($v) { $cands += $v } }
    $git = Get-Command git -ErrorAction SilentlyContinue
    if ($git) {
        $d = Split-Path $git.Source
        foreach ($root in @((Split-Path $d), (Split-Path (Split-Path $d)))) {
            if ($root) { $cands += (Join-Path $root "bin\bash.exe") }
        }
    }
    foreach ($b in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA "Programs"))) {
        if ($b) { $cands += (Join-Path $b "Git\bin\bash.exe") }
    }
    foreach ($c in $cands) { if ($c -and (Test-Path $c -PathType Leaf)) { return $c } }
    return $null
}

function Test-Deps {
    Step "Checking dependencies"
    $missing = @()
    $script:PythonBin = Find-Python
    if ($script:PythonBin) { Ok "python 3 ($($script:PythonBin))" }
    else {
        Warn 'Python 3.10+ with SQLite is required. Set $env:RUNNER_PYTHON to the full path to python.exe or install Python with winget install Python.Python.3.12.'
        $missing += "python"
    }
    $bash = Find-GitBash
    if ($bash) { Ok "Git Bash ($bash) -- runs agent turns" }
    else { Warn "Git Bash not found. Install Git for Windows for agent sessions. Other commands can use PowerShell or cmd." }
    if ($missing.Count -gt 0) { Die "missing required dependencies: $($missing -join ', ') -- install them (see fixes above) and re-run the installer." }
}

# --- Fetch + verify ----------------------------------------------------------
function Get-Payload($platform, $work) {
    $sums = Join-Path $work "SHA256SUMS"
    if ($Dist) {
        Step "Using local artifact dir: $Dist"
        if (Test-Path (Join-Path $Dist "SHA256SUMS")) { Copy-Item (Join-Path $Dist "SHA256SUMS") $sums }
    } else {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
        $base = if ($Version -eq "latest") { "https://github.com/$Repo/releases/latest/download" } else { "https://github.com/$Repo/releases/download/v$Version" }
        try { Invoke-WebRequest -UseBasicParsing -Uri "$base/SHA256SUMS" -OutFile $sums } catch { Die "SHA256SUMS unavailable" }
    }
    if (-not (Test-Path $sums)) { Die "no SHA256SUMS" }
    if ($Version -eq "latest") {
        $versions = @(Get-Content $sums | ForEach-Object {
            if ($_ -match "\s+$Tool-([0-9.]+)-$platform\.zip$") { $Matches[1] }
        })
        if ($versions.Count -ne 1) { Die "expected one Runner version" }
        $script:Version = $versions[0]
    }
    if ($Version -notmatch '^[0-9.]+$') { Die "expected a numeric Runner version" }
    $zip = "$Tool-$Version-$platform.zip"
    $zipPath = Join-Path $work $zip
    if ($Dist) {
        Copy-Item -LiteralPath (Join-Path $Dist $zip) -Destination $zipPath
    } else {
        Step "Downloading $zip from GitHub Releases"
        Invoke-WebRequest -UseBasicParsing -Uri "$base/$zip" -OutFile $zipPath
    }
    Step "Verifying checksum"
    $lines = @(Get-Content $sums | Where-Object { $_ -match "\s\*?$([regex]::Escape($zip))$" })
    if ($lines.Count -ne 1) { Die "expected one checksum entry for $zip" }
    $expected = ($lines[0] -split '\s+')[0].ToLower()
    $actual = (Get-FileHash -Algorithm SHA256 $zipPath).Hash.ToLower()
    if ($expected -ne $actual) { Die "checksum mismatch for $zip (expected $expected, got $actual)" }
    Ok "Checksum verified"
    return $zipPath
}

# Windows permits renaming a running runner-cli.exe before replacement.
function Move-Aside($exe) {
    if (Test-Path $exe) {
        $old = "$exe.old-$([guid]::NewGuid())"
        Move-Item -LiteralPath $exe -Destination $old
        return $old
    }
}

function Install-Payload($zipPath, $work) {
    Step "Extracting payload"
    $stage = Join-Path $work "stage"
    Expand-Archive -Path $zipPath -DestinationPath $stage -Force
    $root = Join-Path $stage $Tool
    if (-not (Test-Path $root)) { Die "unexpected archive layout (no $Tool\ folder)" }
    $prior = "$InstallDir.previous.$([guid]::NewGuid())"
    $next = "$InstallDir.stage.$([guid]::NewGuid())"
    New-Item -ItemType Directory -Force -Path $DataHome | Out-Null
    Copy-Item $root $next -Recurse
    [IO.File]::WriteAllText((Join-Path $next "PREFIX"), $Prefix, [Text.Encoding]::ASCII)
    & $script:PythonBin (Join-Path $next "core\runner_core.py") diagnostics
    if ($LASTEXITCODE -ne 0) { Die "Invalid staged payload" }
    if (Test-Path $PathMarker) { Copy-Item $PathMarker $next }
    [IO.File]::WriteAllText((Join-Path $next "python.path"), $script:PythonBin)
    New-Item -ItemType File -Path (Join-Path $next ".runner-payload") | Out-Null
    if (Test-Path $InstallDir) { Move-Item $InstallDir $prior }
    try { Move-Item $next $InstallDir }
    catch {
        if (Test-Path $prior) { Move-Item $prior $InstallDir }
        throw
    }
    if (Test-Path (Join-Path $prior ".runner-payload") -PathType Leaf) {
        if (-not ((Get-Item -LiteralPath $prior).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-Item -LiteralPath $prior -Recurse -Force -ErrorAction Continue
        }
    } elseif (Test-Path $prior) {
        Info "Previous installation retained at $prior"
    }
    Ok "Installed to $InstallDir"
}

# runner-cli.exe is copied (Windows symlinks need admin or Developer Mode);
# runnerlog.cmd is a shim that calls the installed lib\runnerlog.cmd.
function Install-Clis {
    Step "Putting the CLIs on PATH ($BinDir)"
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    $exe = Join-Path $BinDir $CliName
    $old = Move-Aside $exe
    try { Copy-Item (Join-Path $PayloadBin "runner-cli.exe") $exe }
    catch {
        if ($old) { Move-Item -LiteralPath $old -Destination $exe -Force }
        throw
    }
    if ($old) { Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue }
    Ok "Copied $exe"
    $shim = "@echo off`r`nrem $Prefix-mcp shim`r`n""$InstallDir\lib\runnerlog.cmd"" %*`r`nexit /b %ERRORLEVEL%`r`n"
    [IO.File]::WriteAllText((Join-Path $BinDir $LogName), $shim)
    Ok "Wrote $(Join-Path $BinDir $LogName)"
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @(); if ($userPath) { $parts = @($userPath.Split(';') | Where-Object { $_ }) }
    if ($parts -notcontains $BinDir) {
        [Environment]::SetEnvironmentVariable("Path", (($parts + $BinDir) -join ';'), "User")
        Set-Content -Path $PathMarker -Value $BinDir -Encoding ASCII
        Ok "Added $BinDir to the user PATH (open a new terminal to pick it up)"
    } else { Ok "$BinDir already on the user PATH" }
    if (-not (($env:Path.Split(';')) -contains $BinDir)) { $env:Path = "$env:Path;$BinDir" }
}

function Register-Agents([switch]$Remove) {
    if ($NoRegister -or $env:RUNNER_MCP_NO_REGISTER) { return }
    $register = Join-Path $InstallDir "core\register.py"
    if ($Remove -and -not (Test-Path $register)) { return }
    try {
        if ($Remove) {
            $python = Find-Python
            if (-not $python) { throw "Python unavailable for MCP cleanup" }
            & $python $register --remove
        } else {
            & $script:PythonBin $register
        }
        if ($LASTEXITCODE -ne 0) { $script:RegistrationFailed = $true }
    } catch {
        Warn "$_"
        $script:RegistrationFailed = $true
    }
}

function Test-OursInBin($name) {
    $p = Join-Path $BinDir $name
    if (-not (Test-Path -LiteralPath $p -PathType Leaf)) { return $false }
    if ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { return $false }
    if ($name -eq $LogName) { return [bool](Select-String -Path $p -SimpleMatch "rem $Prefix-mcp shim" -Quiet) }
    $mine = Join-Path $PayloadBin "runner-cli.exe"
    if (-not (Test-Path $mine)) { return $false }
    return (Get-FileHash $p).Hash -eq (Get-FileHash $mine).Hash
}

function Invoke-Uninstall {
    Write-Host ""
    Step "Uninstalling $Tool"
    if (-not $Yes) { Warn "DRY RUN -- nothing will be removed. Re-run with -Yes to proceed." }
    Write-Host ""
    if (Test-Path $InstallDir) {
        if (-not (Test-Path (Join-Path $InstallDir ".runner-payload") -PathType Leaf) -or
            ((Get-Item -LiteralPath $InstallDir).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Die "Preserving unmarked or linked directory $InstallDir. Use its original uninstaller."
        }
    }
    if ($Yes) { Register-Agents -Remove }

    foreach ($name in @($CliName, $LogName)) {
        $p = Join-Path $BinDir $name
        if (Test-OursInBin $name) {
            if ($Yes) { Remove-Item $p -Force; Ok "removed $p" } else { Info "would remove $p" }
        } elseif (Test-Path $p) { Warn "$p is not from this install -- leaving it alone" }
    }
    $addedPath = Test-Path $PathMarker

    if (Test-Path $InstallDir) {
        if ($Yes) {
            try { Remove-Item $InstallDir -Recurse -Force; Ok "removed $InstallDir" }
            catch { Warn "could not remove all of $InstallDir (a runner-cli or run still open?): $_" }
        } else { Info "would remove $InstallDir (program files)" }
    } else { Info "install dir not found: $InstallDir" }

    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $otherCli = Get-ChildItem -LiteralPath $BinDir -Filter '*-cli.exe' -ErrorAction SilentlyContinue
    if (-not $otherCli -and $addedPath -and $userPath -and ($userPath.Split(';') -contains $BinDir)) {
        if ($Yes) {
            [Environment]::SetEnvironmentVariable("Path", (($userPath.Split(';') | Where-Object { $_ -and $_ -ne $BinDir }) -join ';'), "User")
            Ok "removed $BinDir from the user PATH"
        } else { Info "would remove $BinDir from the user PATH" }
    }

    if ($Yes) { Ok "$Tool uninstalled."; Info "Per-project .$Prefix\ run data was left untouched." }
    else { Warn "Dry run complete. Re-run with -Yes to actually uninstall." }
    if ($script:RegistrationFailed) {
        Die "Some MCP registrations may remain. Check the client errors above and remove those entries manually."
    }
    Write-Host ""
}

# --- Main --------------------------------------------------------------------
function Invoke-Install {
    Write-Host ""
    Step "Installing $Tool v$Version"
    $platform = Get-Platform
    Info "Platform: $platform"
    Test-Deps
    # Compare against the previous payload before replacing it.
    foreach ($name in @($CliName, $LogName)) {
        $path = Join-Path $BinDir $name
        if ((Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue) -and -not (Test-OursInBin $name)) {
            Die "$path belongs to another installation. Move it before installing Runner."
        }
    }
    $work = Join-Path ([IO.Path]::GetTempPath()) ("runner-mcp-install-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $work | Out-Null
    try {
        $zip = Get-Payload $platform $work
        Install-Payload $zip $work
    } finally {
        Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
    }
    Install-Clis
    Register-Agents
    Write-Host ""
    Ok "$Tool v$Version installed to $InstallDir"
    Info "CLIs: $BinDir\$CliName, $BinDir\$LogName"
    if ($script:RegistrationFailed) {
        Die "MCP registration incomplete. Fix the client errors above and rerun, or use -NoRegister for a CLI-only install."
    }
    Info "Restart your agent (Claude Code / Codex / Copilot / opencode / Grok / VS Code) to load the MCP server."
    Write-Host ""
}

$script:RegistrationFailed = $false
if ($Uninstall) { Invoke-Uninstall } else { Invoke-Install }
