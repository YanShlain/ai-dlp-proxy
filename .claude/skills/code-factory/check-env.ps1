# Checks the tools the code factory needs. Run from the repo root: .claude/skills/code-factory/check-env.ps1
$failed = 0
function Test-Tool([string]$label, [scriptblock]$probe, [string]$fix, [bool]$optional = $false) {
    try {
        $lines = @(& $probe 2>$null)  # read everything: cutting the pipeline short fakes a failed exit code
        if ($LASTEXITCODE -ne 0 -or -not $lines) { throw "missing" }
        $out = $lines[0]
        Write-Host ("ok       {0,-22} {1}" -f $label, $out)
    } catch {
        $tag = if ($optional) { "optional" } else { "MISSING " }
        Write-Host ("{0} {1,-22} {2}" -f $tag, $label, $fix)
        if (-not $optional) { $script:failed++ }
    }
}
Test-Tool "python 3.12+" { python -c "import sys; assert sys.version_info >= (3, 12); print(sys.version.split()[0])" } "install Python 3.12 or newer"
Test-Tool "ruff, mypy, pytest" { python -c "import ruff, mypy, pytest; print('installed')" } "python -m pip install --user ruff mypy pytest"
Test-Tool "uv" { uv --version } "https://docs.astral.sh/uv/getting-started/installation/"
Test-Tool "node (full stack)" { node --version } "install Node.js 20 or newer"
Test-Tool "npm (full stack)" { npm --version } "comes with Node.js"
Test-Tool "git" { git --version } "install Git"
Test-Tool "docker (package check)" { docker info --format "{{.ServerVersion}}" } "start Docker Desktop" $true
if ($failed) { Write-Host "`n$failed required tool(s) missing."; exit 1 }
Write-Host "`nReady."
