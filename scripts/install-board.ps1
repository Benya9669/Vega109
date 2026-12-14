# Windows PowerShell 5.1 and PowerShell 7. The board prompts for sudo in its own TTY.
[CmdletBinding()]
param(
    [ValidatePattern('^[a-zA-Z_][a-zA-Z0-9_-]*@[a-zA-Z0-9][a-zA-Z0-9.-]*$')]
    [string]$Board,
    [string]$ReleaseDir,
    [switch]$CheckOnly,
    [switch]$KeepModules
)
$ErrorActionPreference = 'Stop'
if (!$ReleaseDir) {
    $ReleaseDir = $PSScriptRoot
    if ((Split-Path -Leaf $PSScriptRoot) -eq 'scripts') {
        $repo = Split-Path -Parent $PSScriptRoot
        $versionFile = Join-Path $repo 'backend\vega\__init__.py'
        $version = [regex]::Match([IO.File]::ReadAllText($versionFile), '__version__ = "(\d+\.\d+\.\d+(?:-rc\d+)?)"').Groups[1].Value
        if (!$version) { throw 'Cannot determine Vega version.' }
        $ReleaseDir = Join-Path (Join-Path $repo 'dist') ($version -replace '^.*-(rc\d+)$','$1')
    }
}
$files = @(Get-ChildItem -LiteralPath $ReleaseDir -File | Where-Object {
    $_.Name -cmatch '^vega-\d+\.\d+\.\d+(-rc\d+)?\.tar\.gz$'
})
if ($files.Count -ne 1) { throw 'Expected one Vega installer archive in ReleaseDir.' }
$file = $files[0]
$name = $file.Name
$folder = $name.Substring(0,$name.Length-7)
$sidecar = $file.FullName + '.sha256'
$signature = $file.FullName + '.sig'
if ((Get-Item -LiteralPath $signature).Length -ne 64) { throw 'Expected an Ed25519 signature.' }
$pin = '73e84b54d8f3139c03e8dced5056ef5ffdceba7bd1e636b95f97cb3950aff108'
$expected = [IO.File]::ReadAllText($sidecar).Trim()
$sha = [Security.Cryptography.SHA256]::Create()
$stream = [IO.File]::OpenRead($file.FullName)
try { $digest = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-','') }
finally { $stream.Dispose(); $sha.Dispose() }
if ($expected -ne "$digest  $name") { throw 'Vega SHA-256 mismatch.' }
$entries = & tar.exe -tf $file.FullName
if ($LASTEXITCODE -ne 0 -or $entries -cnotcontains "$folder/packaging/vega-update.pub" -or $entries -cnotcontains "$folder/packaging/ota.py") {
    throw 'Expected the signed Vega OTA release. Use the GitHub Release instead of a CI test archive.'
}
Write-Host "$name SHA-256 OK"
if ($CheckOnly) { return }
if (!$Board) { throw 'Specify -Board user@host.' }
Get-Command scp.exe,ssh.exe -ErrorAction Stop | Out-Null
$remote = 'vega-setup-' + [guid]::NewGuid().ToString('N')
& ssh.exe $Board "mkdir -m 700 -- $remote"
if ($LASTEXITCODE -ne 0) { throw 'Cannot prepare staging directory on board.' }
Write-Host "Staging in ~/$remote"
& scp.exe $file.FullName $sidecar $signature "${Board}:$remote/"
if ($LASTEXITCODE -ne 0) { throw 'SCP failed. Installation was not started.' }
$mode = if ($KeepModules) { '--non-interactive' } else { '--tui' }
& ssh.exe -tt $Board "cd $remote && sha256sum -c $name.sha256 && tar -xOf $name $folder/packaging/vega-update.pub > verification.pub && printf '%s  verification.pub\n' '$pin' | sha256sum -c - && openssl pkeyutl -verify -rawin -pubin -inkey verification.pub -sigfile $name.sig -in $name && tar -xzf $name && cd $folder && export TERM=xterm-256color && sudo ./install.sh $mode"
if ($LASTEXITCODE -ne 0) { throw "SSH or installer exited with code $LASTEXITCODE." }
