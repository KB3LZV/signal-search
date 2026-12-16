<#
.SYNOPSIS
  Installs Signal Search (Signal Warden web SDR receiver) on Windows 10/11 (64-bit).

.DESCRIPTION
  Everything goes into one folder under your user profile; no admin rights are needed except
  for the optional firewall rule. It installs:
    * a private Python (Miniforge) with NumPy, SciPy, aiohttp and SoapySDR
    * SoapySDR modules for RTL-SDR, Airspy, Airspy HF+, HackRF and SoapyRemote
    * DSD-FME for DMR / P25 / YSF / NXDN / D-STAR (from its GitHub releases)
    * Start menu and desktop shortcuts

.PARAMETER InstallDir   Where to install (default: %LOCALAPPDATA%\SignalSearch)
.PARAMETER AllowLan     Add a Windows Firewall rule so phones/tablets on your home (Private) network can connect
.PARAMETER AutoStart    Start Signal Search when you log in
.PARAMETER NoDecoders   Skip DSD-FME
.PARAMETER NoShortcuts  Don't create shortcuts
.PARAMETER Uninstall    Remove Signal Search (keeps your settings and recordings)

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File windows\install.ps1 -AllowLan
#>
[CmdletBinding()]
param(
  [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'SignalSearch'),
  [switch]$AllowLan,
  [switch]$AutoStart,
  [switch]$NoDecoders,
  [switch]$NoShortcuts,
  [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'          # makes Invoke-WebRequest much faster on Windows PowerShell 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Get-File($uri, $outFile) {
  # retry a few times: GitHub downloads occasionally time out (HTTP 502/504)
  for ($i = 1; $i -le 4; $i++) {
    try { Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile $outFile; return }
    catch {
      if ($i -eq 4) { throw }
      Write-Warning "Download failed ($($_.Exception.Message)); retrying in $(5 * $i) seconds..."
      Start-Sleep -Seconds (5 * $i)
    }
  }
}

function Say($msg) { Write-Host "`n==> $msg" -ForegroundColor Yellow }
function Info($msg) { Write-Host "    $msg" }

$RepoRoot   = Split-Path -Parent $PSScriptRoot
$CondaDir   = Join-Path $InstallDir 'conda'
$AppDir     = Join-Path $InstallDir 'app'
$Launcher   = Join-Path $InstallDir 'Start Signal Search.cmd'
$StartMenu  = Join-Path ([Environment]::GetFolderPath('Programs')) 'Signal Search.lnk'
$Desktop    = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Signal Search.lnk'
$StartupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Signal Search.lnk'
$RuleName   = 'Signal Search'

function Invoke-Elevated($command) {
  $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
             ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
  if ($isAdmin) { Invoke-Expression $command; return }
  Info 'Windows will ask for permission to change the firewall.'
  Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $command
}

# ------------------------------------------------------------------ uninstall
if ($Uninstall) {
  Say 'Removing Signal Search'
  Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -like "$CondaDir*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
  foreach ($l in $StartMenu, $Desktop, $StartupLnk) { if (Test-Path $l) { Remove-Item $l -Force } }
  if (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue) {
    Invoke-Elevated "Remove-NetFirewallRule -DisplayName '$RuleName'"
  }
  if (Test-Path $InstallDir) { Remove-Item $InstallDir -Recurse -Force }
  Info 'Done. Your settings (%APPDATA%\SignalSearch) and recordings (Documents\Signal Search) were kept.'
  exit 0
}

if (-not [Environment]::Is64BitOperatingSystem) { throw 'Signal Search needs 64-bit Windows.' }
if ($InstallDir -match ' ') {
  # conda does not like spaces in its path (e.g. a user name with a space)
  $InstallDir = Join-Path $env:SystemDrive 'SignalSearch'
  $CondaDir = Join-Path $InstallDir 'conda'; $AppDir = Join-Path $InstallDir 'app'
  $Launcher = Join-Path $InstallDir 'Start Signal Search.cmd'
  Info "Your profile path has a space in it, so Signal Search will install to $InstallDir"
}
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

# ------------------------------------------------------------------ Python + SDR libraries
$Python = Join-Path $CondaDir 'python.exe'
if (-not (Test-Path $Python)) {
  Say 'Downloading Python (Miniforge)'
  $mf = Join-Path $env:TEMP 'Miniforge3-Windows-x86_64.exe'
  Get-File 'https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Windows-x86_64.exe' $mf
  Say 'Installing Python (about a minute)'
  $p = Start-Process -FilePath $mf -Wait -PassThru -ArgumentList "/InstallationType=JustMe /RegisterPython=0 /AddToPath=0 /NoRegistry=1 /NoShortcuts=1 /S /D=$CondaDir"
  if ($p.ExitCode -ne 0 -or -not (Test-Path $Python)) { throw "Miniforge install failed (exit $($p.ExitCode))" }
  Remove-Item $mf -Force -ErrorAction SilentlyContinue
}

Say 'Installing NumPy, SciPy, aiohttp and SoapySDR with radio modules (a few minutes)'
$pkgs = @('numpy', 'scipy', 'aiohttp', 'websocket-client', 'soapysdr', 'soapysdr-module-rtlsdr', 'soapysdr-module-airspy',
          'soapysdr-module-airspyhf', 'soapysdr-module-hackrf', 'soapysdr-module-remote', 'rtl-sdr')
& (Join-Path $CondaDir 'Scripts\conda.exe') install -y -q -p $CondaDir -c conda-forge @pkgs
if ($LASTEXITCODE -ne 0) { throw 'conda could not install the Python packages' }

# ------------------------------------------------------------------ the app itself
Say 'Copying Signal Search'
if (Test-Path $AppDir) { Remove-Item $AppDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null
foreach ($item in 'signalsearch', 'web', 'docs', 'tests', 'README.md', 'LICENSE') {
  Copy-Item -Recurse -Force (Join-Path $RepoRoot $item) $AppDir
}

# ------------------------------------------------------------------ DSD-FME
$DsdExe = $null
if (-not $NoDecoders) {
  Say 'Downloading DSD-FME (DMR, P25, YSF, NXDN, D-STAR)'
  try {
    $rel = Invoke-RestMethod -UseBasicParsing -Uri 'https://api.github.com/repos/lwvmobile/dsd-fme/releases/latest' -Headers @{ 'User-Agent' = 'SignalSearch-installer' }
    $assets = @($rel.assets)
    $asset = $assets | Where-Object { $_.name -match '\.zip$' -and $_.name -match '(?i)(win|cygwin)' -and $_.name -match '64' } | Select-Object -First 1
    if (-not $asset) { $asset = $assets | Where-Object { $_.name -match '\.zip$' -and $_.name -notmatch '(?i)(32|x86|source)' } | Select-Object -First 1 }
    if (-not $asset) { $asset = $assets | Where-Object { $_.name -match '\.(zip|7z)$' } | Select-Object -First 1 }
    if (-not $asset) { throw "no Windows download found in release $($rel.tag_name)" }
    Info "$($rel.tag_name): $($asset.name)"
    $zip = Join-Path $env:TEMP $asset.name
    Get-File $asset.browser_download_url $zip
    $dsdDir = Join-Path $InstallDir 'dsd-fme'
    if (Test-Path $dsdDir) { Remove-Item $dsdDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $dsdDir | Out-Null
    if ($zip -match '\.zip$') { Expand-Archive -Path $zip -DestinationPath $dsdDir -Force }
    else { & tar.exe -xf $zip -C $dsdDir }
    Remove-Item $zip -Force -ErrorAction SilentlyContinue
    $DsdExe = Get-ChildItem -Path $dsdDir -Recurse -Filter 'dsd-fme*.exe' | Sort-Object { $_.Name.Length } | Select-Object -First 1 -ExpandProperty FullName
    if ($DsdExe) { Info "installed $DsdExe" } else { Write-Warning 'DSD-FME was downloaded but dsd-fme.exe was not found inside it.' }
  } catch {
    Write-Warning "DSD-FME could not be installed: $($_.Exception.Message). Everything else still works."
  }
}

# ------------------------------------------------------------------ settings
$cfgScript = @"
import json, os, sys
sys.path.insert(0, r'$AppDir')
from signalsearch.config import Config
c = Config()
dsd = r'$DsdExe'
if dsd:
    c.data['decoders']['dsd_path'] = dsd
c.save()
print('    settings:', c.path)
"@
$cfgFile = Join-Path $env:TEMP 'ss_cfg.py'
Set-Content -Path $cfgFile -Value $cfgScript -Encoding ASCII
& $Python $cfgFile
Remove-Item $cfgFile -Force

# ------------------------------------------------------------------ launcher + shortcuts
Say 'Creating the launcher'
@"
@echo off
title Signal Search
call "$CondaDir\Scripts\activate.bat" "$CondaDir"
if exist "%ProgramFiles%\SDRplay\API\x64" set "PATH=%ProgramFiles%\SDRplay\API\x64;%PATH%"
cd /d "$AppDir"
python -m signalsearch %*
if errorlevel 1 pause
"@ | Set-Content -Path $Launcher -Encoding ASCII

function New-Shortcut($path, $argsLine, $style) {
  $sh = New-Object -ComObject WScript.Shell
  $s = $sh.CreateShortcut($path)
  $s.TargetPath = $Launcher
  $s.Arguments = $argsLine
  $s.WorkingDirectory = $AppDir
  $s.IconLocation = (Join-Path $AppDir 'web\img\signal-search.ico')
  $s.WindowStyle = $style
  $s.Description = 'Signal Search - Signal Warden web SDR receiver'
  $s.Save()
}
if (-not $NoShortcuts) {
  New-Shortcut $StartMenu '--open' 7
  New-Shortcut $Desktop '--open' 7
  Info 'Start menu and desktop shortcuts: "Signal Search"'
}
if ($AutoStart) { New-Shortcut $StartupLnk '' 7; Info 'Signal Search will start when you log in' }

if ($AllowLan) {
  Say 'Allowing other devices on your home network to connect'
  Invoke-Elevated "if (-not (Get-NetFirewallRule -DisplayName '$RuleName' -ErrorAction SilentlyContinue)) { New-NetFirewallRule -DisplayName '$RuleName' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8073,4532 -Profile Private | Out-Null }"
}

# ------------------------------------------------------------------ summary
Say 'Done'
$ErrorActionPreference = 'Continue'
$found = cmd /c "call `"$CondaDir\Scripts\activate.bat`" `"$CondaDir`" && python -c `"import SoapySDR; print(len(SoapySDR.Device.enumerate()))`"" 2>&1 | Select-Object -Last 1
Info "SoapySDR radios found right now: $found"
Info 'Start it from the "Signal Search" shortcut, or run:'
Info "    `"$Launcher`" --open"
Info 'Then open http://localhost:8073/ (other devices: http://<this-PC-address>:8073/).'
Write-Host ''
Info 'RTL-SDR / HackRF on Windows: install the WinUSB driver once with Zadig (https://zadig.akeo.ie),'
Info '  choosing "Bulk-In, Interface (Interface 0)" for an RTL-SDR.'
Info 'SDRplay RSP1A: not supported on Windows yet. Use it on the Raspberry Pi / Linux install,'
Info '  or share it from another machine with SoapyRemote.'
if (-not $AllowLan) { Info 'Phones and tablets: run this installer again with -AllowLan to open the firewall on your home network.' }
