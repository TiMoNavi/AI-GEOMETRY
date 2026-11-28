$ErrorActionPreference = 'Stop'
$demoRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$repository = (Get-Item -LiteralPath $demoRoot).Parent.Parent.FullName
$webDirectory = Join-Path $repository 'web'
$env:ANGRID_DB = Join-Path $demoRoot 'workbench.sqlite3'
$env:ANGRID_API_URL = $null
$env:PYTHON = (Get-Command python -CommandType Application | Select-Object -First 1).Source
Start-Process -FilePath (Get-Command node -CommandType Application | Select-Object -First 1).Source -ArgumentList @(
    'node_modules/vite/bin/vite.js', '--host', '127.0.0.1', '--port', '5195', '--strictPort'
) -WorkingDirectory $webDirectory -WindowStyle Hidden
