<#
.SYNOPSIS
Build the local backend using the pinned public Dify runtime.
.DESCRIPTION
Requires a running Docker Linux engine. Builds for linux/amd64 by default and
loads the result locally. The Dockerfile checks dependency compatibility offline.
Does not push images, start application services, or migrate databases.
#>
[CmdletBinding()]
param(
    [string]$ImageName = 'dify-api-local:1.13.4-community',
    [ValidateSet('linux/amd64', 'linux/arm64')]
    [string]$Platform = 'linux/amd64'
)

$ErrorActionPreference = 'Stop'
Get-Command docker -ErrorAction Stop | Out-Null
$engineType = docker info --format '{{.OSType}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Docker engine is unavailable. Start Docker Desktop with Linux containers first.'
}
if ($engineType -ne 'linux') {
    throw 'This image requires Docker Desktop to use Linux containers.'
}

$dockerfilePath = Join-Path $PSScriptRoot 'Dockerfile.community'
docker build --platform $Platform --file $dockerfilePath --tag $ImageName $PSScriptRoot
if ($LASTEXITCODE -ne 0) {
    throw 'Community backend image build failed; review the Docker output above.'
}

docker image inspect $ImageName --format '{{.Id}} {{.Os}}/{{.Architecture}}'
if ($LASTEXITCODE -ne 0) {
    throw 'The built image could not be inspected.'
}
Write-Output "Built local image: $ImageName"
