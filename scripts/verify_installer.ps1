<#
.SYNOPSIS
Automated sandboxed install / smoke-test / upgrade / uninstall premortem for UTT-Setup.
Uses $env:TEMP\utt_installer_test cleanly without altering existing user tunes.
#>
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$ExpectedVersion = "1.3.2"
$InstallerPath = Join-Path $Root "dist\installer\UTT-Setup-$ExpectedVersion.exe"
if (-not (Test-Path $InstallerPath)) {
    $Fallback = Get-ChildItem (Join-Path $Root "dist\installer\UTT-Setup-*.exe") -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ($Fallback) {
        $InstallerPath = $Fallback.FullName
    } else {
        throw "Installer executable not found in dist\installer\."
    }
}

$TestDir = Join-Path $env:TEMP "utt_installer_test"
$UserDataDir = Join-Path $env:LOCALAPPDATA "RewCarTuner"
$MarkerPath = Join-Path $UserDataDir "_installer_premortem_marker.txt"
$MarkerContent = "UTT_PREMORTEM_KEEP_$([DateTime]::UtcNow.ToString('o'))"

if (Test-Path $TestDir) {
    Remove-Item -Path $TestDir -Recurse -Force -ErrorAction SilentlyContinue
}

try {
    Write-Host "[1/4] Clean silent install into $TestDir..." -ForegroundColor Cyan
    $InstallArgs = "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /CURRENTUSER /DIR=`"$TestDir`""
    $Proc1 = Start-Process -FilePath $InstallerPath -ArgumentList $InstallArgs -Wait -PassThru
    if ($Proc1.ExitCode -ne 0) {
        throw "Clean silent install failed with exit code $($Proc1.ExitCode)"
    }

    $InstalledExe = Join-Path $TestDir "RewCarTuner.exe"
    $UninstallerExe = Join-Path $TestDir "unins000.exe"
    if (-not (Test-Path $InstalledExe)) { throw "Installed binary missing: $InstalledExe" }
    if (-not (Test-Path $UninstallerExe)) { throw "Uninstaller missing: $UninstallerExe" }

    Write-Host "[2/4] Running smoke test & dev_sim exclusion check on installed binary..." -ForegroundColor Cyan
    if (Test-Path (Join-Path $TestDir "_internal\dev_sim")) {
        throw "dev_sim was bundled inside installed _internal directory!"
    }
    $SmokeJsonRaw = (& $InstalledExe --smoke-test | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Installed binary --smoke-test failed (exit $LASTEXITCODE): $SmokeJsonRaw"
    }
    $SmokeObj = $SmokeJsonRaw | ConvertFrom-Json
    if ($SmokeObj.smoke_test -ne "passed") { throw "Unexpected smoke_test value: $($SmokeObj.smoke_test)" }
    if ($SmokeObj.health.version -ne $ExpectedVersion) {
        throw "Version mismatch: expected $ExpectedVersion, got $($SmokeObj.health.version)"
    }
    if (-not $SmokeObj.health.frozen) { throw "Expected health.frozen to be true" }
    Write-Host "  Smoke OK: version=$($SmokeObj.health.version) frozen=$($SmokeObj.health.frozen)" -ForegroundColor Green

    Write-Host "[3/4] Testing upgrade / reinstall over existing install & user-data preservation..." -ForegroundColor Cyan
    New-Item -ItemType Directory -Path $UserDataDir -Force | Out-Null
    Set-Content -Path $MarkerPath -Value $MarkerContent -Encoding UTF8

    $Proc2 = Start-Process -FilePath $InstallerPath -ArgumentList $InstallArgs -Wait -PassThru
    if ($Proc2.ExitCode -ne 0) {
        throw "Upgrade reinstall failed with exit code $($Proc2.ExitCode)"
    }
    if (-not (Test-Path $MarkerPath) -or ((Get-Content $MarkerPath -Raw).Trim() -ne $MarkerContent)) {
        throw "User-data marker file was modified or deleted during upgrade!"
    }
    $SmokeUpgradeRaw = (& $InstalledExe --smoke-test | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Post-upgrade --smoke-test failed (exit $LASTEXITCODE): $SmokeUpgradeRaw"
    }
    Write-Host "  Upgrade OK: user-data marker intact & post-upgrade smoke passed" -ForegroundColor Green

    Write-Host "[4/4] Running clean silent uninstall..." -ForegroundColor Cyan
    $ProcUninst = Start-Process -FilePath $UninstallerExe -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART" -Wait -PassThru
    if ($ProcUninst.ExitCode -ne 0) {
        throw "Silent uninstall failed with exit code $($ProcUninst.ExitCode)"
    }
    Start-Sleep -Seconds 2
    if (Test-Path $InstalledExe) {
        throw "RewCarTuner.exe still present after silent uninstall: $InstalledExe"
    }
    if (-not (Test-Path $MarkerPath) -or ((Get-Content $MarkerPath -Raw).Trim() -ne $MarkerContent)) {
        throw "User-data marker file in $UserDataDir was deleted by uninstaller!"
    }

    $Item = Get-Item $InstallerPath
    $Hash = (Get-FileHash -Path $InstallerPath -Algorithm SHA256).Hash
    $SizeMB = [Math]::Round($Item.Length / 1MB, 2)
    Write-Host "INSTALLER_PREMORTEM_PASSED" -ForegroundColor Green
    Write-Output "INSTALLER_PATH=$($Item.FullName)"
    Write-Output "INSTALLER_SIZE_BYTES=$($Item.Length)"
    Write-Output "INSTALLER_SIZE_MB=$SizeMB"
    Write-Output "INSTALLER_SHA256=$Hash"
}
finally {
    if (Test-Path $MarkerPath) {
        Remove-Item -Path $MarkerPath -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path $TestDir) {
        Remove-Item -Path $TestDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
