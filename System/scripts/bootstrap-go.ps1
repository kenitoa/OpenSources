[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$manifest = Get-Content -LiteralPath (Join-Path $projectRoot 'tools\go-toolchain.json') -Raw | ConvertFrom-Json
$toolsDir = Join-Path $projectRoot '.tools'
$goDir = Join-Path $toolsDir 'go'
$goExe = Join-Path $goDir 'bin\go.exe'
if (Test-Path -LiteralPath $goExe) {
    $installedVersion = & $goExe version
    if ($LASTEXITCODE -ne 0 -or $installedVersion -notmatch [regex]::Escape($manifest.version)) {
        throw 'Existing project Go toolchain differs from the pinned manifest. Preserve it and review the upgrade.'
    }
    Write-Output $installedVersion
    exit 0
}
python -X utf8 (Join-Path $PSScriptRoot 'bootstrap-go.py')
if ($LASTEXITCODE -ne 0) { throw 'Pinned Go bootstrap failed.' }
& $goExe version
if ($LASTEXITCODE -ne 0) { throw 'Extracted Go could not execute.' }
