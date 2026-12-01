<#
.SYNOPSIS
One-command release build script for REW Car Tuner (Windows).
Builds frontend/dist, freezes desktop/main.py via PyInstaller, smoke-tests the
frozen executable, and runs Inno Setup (ISCC.exe) if installed.
#>
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Push-Location $Root
try {
    Write-Host "[1/4] Building React frontend (frontend/dist)..." -ForegroundColor Cyan
    Push-Location (Join-Path $Root "frontend")
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
    Pop-Location

    $PyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"
    if (-not (Test-Path $PyInstaller)) {
        throw "PyInstaller not found in .venv. Run: .venv\Scripts\python.exe -m pip install -e '.[build]'"
    }

    Write-Host "[2/4] Freezing Windows app with PyInstaller (rew-car-tuner.spec)..." -ForegroundColor Cyan
    & $PyInstaller --noconfirm --clean (Join-Path $Root "rew-car-tuner.spec")
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

    $FrozenExe = Join-Path $Root "dist\RewCarTuner\RewCarTuner.exe"
    if (-not (Test-Path $FrozenExe)) {
        throw "Expected frozen executable not found at $FrozenExe"
    }

    Write-Host "[3/4] Smoke-testing frozen RewCarTuner.exe..." -ForegroundColor Cyan
    if (Test-Path (Join-Path $Root "dist\RewCarTuner\_internal\dev_sim")) {
        throw "dev_sim must not be bundled in release build!"
    }
    & $FrozenExe --smoke-test
    if ($LASTEXITCODE -ne 0) { throw "Frozen executable smoke test failed" }

    $IsccPaths = @(
        @(
            (Get-Command "ISCC.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"),
            "C:\Program Files\Inno Setup 7\ISCC.exe",
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
            "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
            "C:\Program Files\Inno Setup 6\ISCC.exe"
        ) | Where-Object { $_ -and (Test-Path $_) }
    )

    if ($IsccPaths.Count -gt 0) {
        $Iscc = $IsccPaths[0]
        Write-Host "[4/4] Building Windows installer via Inno Setup ($Iscc)..." -ForegroundColor Cyan
        & $Iscc (Join-Path $Root "installer\rew-car-tuner.iss")
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup build failed" }
        $SetupExe = Get-ChildItem (Join-Path $Root "dist\installer\UTT-Setup-*.exe") -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending |
            Select-Object -First 1
        if ($SetupExe) {
            Write-Host "Installer built: $($SetupExe.FullName) ($($SetupExe.Length) bytes)" -ForegroundColor Green
        }
    } else {
        Write-Host "[4/4] Inno Setup (ISCC.exe) not found; skipping .exe installer creation. Frozen app ready at dist\RewCarTuner\" -ForegroundColor Yellow
    }
}
finally {
    Pop-Location
}
