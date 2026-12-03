param(
    [string]$Image = "",
    [string]$Python = "",
    [switch]$NoVenv,
    [switch]$SkipSelftest
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path

# -- Python -----------------------------------------------------------------
# -Python names an interpreter explicitly (CI uses the one setup-python
# installed). Otherwise prefer the py launcher, then python on PATH.
if ($Python) {
    $launcher = $Python
    $launcherArgs = @()
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $launcher = "py"
    $launcherArgs = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $launcher = "python"
    $launcherArgs = @()
} else {
    throw "Python 3 not found. Install it from python.org and tick 'Add to PATH'."
}

$venv = Join-Path $PSScriptRoot ".venv-console-exe"
$pyExe = Join-Path $venv "Scripts\python.exe"
if (-not $NoVenv -and -not (Test-Path -LiteralPath $pyExe)) {
    Write-Host "Creating build venv..."
    & $launcher @launcherArgs -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the venv." }
}
function Invoke-Py {
    param([string[]]$PyArgs)
    if ($NoVenv) { & $launcher @launcherArgs @PyArgs }
    else { & $pyExe @PyArgs }
}

# rns is pinned to the version the Android app installs
# (app/build.gradle.kts), so the exe's gateway and the phone's RNS cannot
# drift apart without someone choosing to change both.
Write-Host "Installing PyInstaller, Reticulum, cryptography and pyserial..."
Invoke-Py -PyArgs @("-m", "pip", "install", "--upgrade", "pip", "pyinstaller", "rns==1.5.7", "cryptography", "pyserial")
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

# -- firmware image ---------------------------------------------------------
if (-not $Image) {
    $candidates = @(
        (Join-Path $root "tracker\microReticulum_Firmware\.pio\build\heltec_wifi_lora_32_V4\rnode_firmware_heltec32v4pa.bin"),
        (Join-Path $root "app\src\main\assets\firmware\rnode_firmware_heltec32v4pa.bin")
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { $Image = $c; break }
    }
}
if (-not $Image -or -not (Test-Path -LiteralPath $Image)) {
    throw ("Firmware image not found. Pass it explicitly:`n" +
           "  .\build_console_exe.ps1 -Image C:\path\to\rnode_firmware_heltec32v4pa.bin")
}
$Image = (Resolve-Path -LiteralPath $Image).Path
Write-Host "Bundling firmware: $Image"

# -- build ------------------------------------------------------------------
$env:RTAK_ROOT = $root
$env:TRACKER_FIRMWARE = $Image
Invoke-Py -PyArgs @("-m", "PyInstaller", "--clean", "--noconfirm", "rtak_console.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

$out = Join-Path $PSScriptRoot "dist\RTAKConsole.exe"
if (-not (Test-Path -LiteralPath $out)) { throw "Build reported success but $out is missing." }

# The exe bundles Reticulum. The licence text and the project notices must
# travel with it; see THIRD-PARTY-NOTICES.md.
$dist = Join-Path $PSScriptRoot "dist"
Copy-Item (Join-Path $root "LICENSE") $dist -Force
Copy-Item (Join-Path $root "THIRD-PARTY-NOTICES.md") $dist -Force
Copy-Item (Join-Path $root "licenses\RETICULUM.txt") $dist -Force

# -- smoke test -------------------------------------------------------------
# The exe starts the real server on ephemeral ports and asks its own console
# API for the board list, firmware and state. It needs no board or browser.
if (-not $SkipSelftest) {
    Write-Host "Running the bundle selftest..."
    & $out --selftest
    if ($LASTEXITCODE -ne 0) { throw "The built exe failed its selftest." }
}

Write-Host ""
Write-Host "Built: $out"
Write-Host "The console and one firmware image are inside the exe."
Write-Host "Double-click it; the browser opens on the keyed console address."
