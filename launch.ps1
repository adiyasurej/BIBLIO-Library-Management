$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$exe = $null
$prefix = @()
foreach ($candidate in @('python','py')) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) {
        $argsForPython = @()
        if ($candidate -eq 'py') { $argsForPython = @('-3') }
        & $candidate @argsForPython -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>$null
        if ($LASTEXITCODE -eq 0) { $exe = $candidate; $prefix = $argsForPython; break }
    }
}
if (-not $exe) { throw 'Python 3.10 or newer is required.' }
& $exe @prefix -m unittest discover -s tests -v
if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
& $exe @prefix app.py --open
