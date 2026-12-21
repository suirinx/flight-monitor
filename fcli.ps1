# Fast launcher for flight_cli.py (Windows PowerShell 5.1+)
# Uses local .venv directly with -B (no __pycache__) and -X utf8 to avoid uv startup overhead,
# falling back to `uv run python -B -X utf8` when .venv is absent.

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$cliScript = Join-Path $PSScriptRoot '.agents\skills\flight-monitor\scripts\flight_cli.py'

# Preserve unquoted comma-separated PowerShell values (e.g. --providers google,kiwi --currencies EUR,USD)
$fwdArgs = @()
foreach ($a in $args) {
    if ($a -is [System.Array]) {
        $fwdArgs += ($a -join ',')
    } else {
        $fwdArgs += $a
    }
}

if (Test-Path -LiteralPath $venvPython -PathType Leaf) {
    & $venvPython -B -X utf8 $cliScript @fwdArgs
} else {
    & uv run --project $PSScriptRoot python -B -X utf8 $cliScript @fwdArgs
}
exit $LASTEXITCODE
