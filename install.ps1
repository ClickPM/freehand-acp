$ErrorActionPreference = "Stop"

$InstallSpec = if ($env:FREEHAND_ACP_INSTALL_SPEC) { $env:FREEHAND_ACP_INSTALL_SPEC } else { "git+https://github.com/ClickPM/freehand-acp.git" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "Installing uv..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $env:Path = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:Path"
}

Write-Host "Installing freehand-acp from $InstallSpec..."
$UvArgs = @("tool", "install", "--force")
if ($env:FREEHAND_ACP_PYTHON) {
    $UvArgs += @("--python", $env:FREEHAND_ACP_PYTHON)
}
$UvArgs += $InstallSpec
& uv @UvArgs
if ($LASTEXITCODE -ne 0) {
    throw "uv tool install failed with exit code $LASTEXITCODE"
}

$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
$BinCmd = Get-Command freehand-acp -ErrorAction SilentlyContinue
$BinPath = if ($BinCmd) { $BinCmd.Source } else { Join-Path $env:USERPROFILE ".local\bin\freehand-acp.exe" }

if (-not (Test-Path $BinPath)) {
    throw "freehand-acp was installed but not found at $BinPath. Add $env:USERPROFILE\.local\bin to PATH and run 'freehand-acp install-t3'."
}

Write-Host "Registering Freehand as an ACP provider in T3 Code..."
& $BinPath install-t3 @args
if ($LASTEXITCODE -ne 0) {
    throw "freehand-acp install-t3 failed with exit code $LASTEXITCODE"
}

Write-Host "Done. Reload providers in T3 Code to start using Freehand."
