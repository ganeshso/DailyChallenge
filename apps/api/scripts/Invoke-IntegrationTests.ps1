[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$integrationFile = Join-Path $PSScriptRoot '..\.env.integration'
$required = @(
    'DAILY_CHALLENGE_TEST_DATABASE_URL',
    'DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER'
)
$optionalOptIns = @(
    'DAILY_CHALLENGE_RUN_INTEGRATION_TESTS',
    'DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS'
)
$allowed = @($required + $optionalOptIns)
if (-not (Test-Path -LiteralPath $integrationFile -PathType Leaf)) {
    throw 'Missing approved apps/api/.env.integration file.'
}

$values = @{}
foreach ($line in Get-Content -LiteralPath $integrationFile) {
    if ($line.Trim().Length -eq 0 -or $line.TrimStart().StartsWith('#')) { continue }
    if ($line -notmatch '^([A-Z][A-Z0-9_]*)=(.*)$') { throw 'Invalid integration environment line.' }
    $key = $Matches[1]
    if ($key -notin $allowed) { throw "Unexpected integration configuration key: $key" }
    if ($values.ContainsKey($key)) { throw "Duplicate integration configuration key: $key" }
    $values[$key] = $Matches[2]
}
foreach ($key in $required) {
    if (-not $values.ContainsKey($key) -or [string]::IsNullOrWhiteSpace($values[$key])) {
        throw "Missing required integration configuration key: $key"
    }
}
foreach ($key in $optionalOptIns) {
    if ($values.ContainsKey($key) -and $values[$key] -ne '0') {
        throw "Integration environment file cannot enable opt-in key: $key"
    }
}

$uv = (Get-Command uv).Name
$arguments = @('run', 'pytest')
$arguments += @('--run-integration', '-m', 'integration and not destructive')
$names = @(
    'DAILY_CHALLENGE_TEST_DATABASE_URL',
    'DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER',
    'DAILY_CHALLENGE_RUN_INTEGRATION_TESTS',
    'DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS'
)
$previous = @{}
foreach ($name in $names) { $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
try {
    $env:DAILY_CHALLENGE_TEST_DATABASE_URL = $values['DAILY_CHALLENGE_TEST_DATABASE_URL']
    $env:DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER = $values['DAILY_CHALLENGE_TEST_POSTGRES_SYSTEM_IDENTIFIER']
    $env:DAILY_CHALLENGE_RUN_INTEGRATION_TESTS = '1'
    $env:DAILY_CHALLENGE_ALLOW_DESTRUCTIVE_TESTS = '0'
    Push-Location (Join-Path $PSScriptRoot '..')
    try {
        & $uv @arguments
        $pytestExitCode = $LASTEXITCODE
    }
    finally { Pop-Location }
}
finally {
    foreach ($name in $names) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
exit $pytestExitCode
