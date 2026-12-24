$ErrorActionPreference = 'Stop'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
Push-Location -LiteralPath $PSScriptRoot
try {
    $options = @(
        '/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/codepage:65001',
        '/out:Motion Camera.exe', '/win32icon:MotionCamera.ico',
        '/reference:Microsoft.Web.WebView2.Core.dll', '/reference:Microsoft.Web.WebView2.WinForms.dll'
    )
    & $compiler @options MotionCamera.cs CameraTuning.cs
    if ($LASTEXITCODE -ne 0) { throw 'Motion Camera build failed.' }
}
finally {
    Pop-Location
}
