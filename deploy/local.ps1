param(
    [ValidateSet('up', 'stop', 'status', 'logs', 'build')]
    [string]$Action = 'up',
    [switch]$Agent365
)
$ErrorActionPreference = 'Stop'
$composeArgs = @('compose', '-p', 'sanhua-local', '--project-directory', (Join-Path $PSScriptRoot 'docker'), '-f', (Join-Path $PSScriptRoot 'docker/docker-compose.yaml'), '-f', (Join-Path $PSScriptRoot 'docker/docker-compose.override.yaml'))
if ($Agent365) {
    $composeArgs += @('-f', (Join-Path $PSScriptRoot 'docker/docker-compose.agent365.yaml'))
}
switch ($Action) {
    'up' { & docker @composeArgs up -d --no-build }
    'stop' { & docker @composeArgs stop }
    'status' { & docker @composeArgs ps }
    'logs' { & docker @composeArgs logs --tail 100 }
    'build' {
        if ($Agent365) {
            $commit = & git -C (Join-Path $PSScriptRoot '..') rev-parse HEAD
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            & docker @composeArgs build --build-arg "COMMIT_SHA=$commit" api
        } else {
            & docker @composeArgs build api web
        }
    }
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
