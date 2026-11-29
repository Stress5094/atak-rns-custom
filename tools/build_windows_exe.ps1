param(
    [string]$Image = "",
    [switch]$NoVenv
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# -- Python -----------------------------------------------------------------
$havePy = $null -ne (Get-Command py -ErrorAction SilentlyContinue)
$havePython = $null -ne (Get-Command python -ErrorAction SilentlyContinue)
if (-not $havePy -and -not $havePython) {
    throw "Python 3 not found. Install it from python.org and tick 'Add to PATH'."
}

$venv = Join-Path $PSScriptRoot ".venv-exe"
$pyExe = Join-Path $venv "Scripts\python.exe"
if (-not $NoVenv -and -not (Test-Path -LiteralPath $pyExe)) {
    Write-Host "Creating build venv..."
    if ($havePy) { & py -3 -m venv $venv } else { & python -m venv $venv }
    if ($LASTEXITCODE -ne 0) { throw "Could not create the venv." }
}
if ($NoVenv) {
    $pyExe = if ($havePy) { "py" } else { "python" }
}

Write-Host "Installing PyInstaller and pyserial..."
if ($NoVenv) {
    if ($havePy) { & py -3 -m pip install --upgrade pyinstaller pyserial }
    else { & python -m pip install --upgrade pyinstaller pyserial }
} else {
    & $pyExe -m pip install --upgrade pip pyinstaller pyserial
}
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

# -- firmware image ---------------------------------------------------------
if (-not $Image) {
    $candidates = @(
        (Join-Path $PSScriptRoot "..\..\microReticulum_Firmware\.pio\build\heltec_wifi_lora_32_V4\rnode_firmware_heltec32v4pa.bin"),
        (Join-Path $PSScriptRoot "..\..\..\rtak-bridge\rtak\app\src\main\assets\firmware\rnode_firmware_heltec32v4pa.bin")
    )
    foreach ($c in $candidates) {
        if (Test-Path -LiteralPath $c) { $Image = $c; break }
    }
}
if (-not $Image -or -not (Test-Path -LiteralPath $Image)) {
    throw ("Firmware image not found. Pass it explicitly:`n" +
           "  .\build_windows_exe.ps1 -Image C:\path\to\rnode_firmware_heltec32v4pa.bin")
}
$Image = (Resolve-Path -LiteralPath $Image).Path
Write-Host "Bundling firmware: $Image"

# -- build ------------------------------------------------------------------
$env:TRACKER_TOOLS = $PSScriptRoot
$env:TRACKER_FIRMWARE = $Image
if ($NoVenv) {
    if ($havePy) { & py -3 -m PyInstaller --clean --noconfirm tracker_flasher.spec }
    else { & python -m PyInstaller --clean --noconfirm tracker_flasher.spec }
} else {
    & $pyExe -m PyInstaller --clean --noconfirm tracker_flasher.spec
}
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }

$out = Join-Path $PSScriptRoot "dist\TrackerFlasher.exe"
Write-Host ""
Write-Host "Built: $out"
Write-Host "The firmware image is inside the exe. Copy it anywhere and double-click."
