function Invoke-ProjectRuntime {
    param([Parameter(Mandatory)][scriptblock]$Action)

    $projectStorageRoot = Split-Path $PSScriptRoot
    $previousStorageEnv = @{}
    try {
        foreach ($line in Get-Content (Join-Path $projectStorageRoot 'app/runtime-paths.env')) {
            if (!$line -or $line.StartsWith('#')) { continue }
            $name, $relative = $line.Split('=', 2)
            $previousStorageEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
            [Environment]::SetEnvironmentVariable($name, (Join-Path $projectStorageRoot $relative), 'Process')
        }
        $previousStorageEnv['UV_MANAGED_PYTHON'] = $env:UV_MANAGED_PYTHON
        $env:UV_MANAGED_PYTHON = 'true'
        $previousStorageEnv['UV_PYTHON_INSTALL_REGISTRY'] = $env:UV_PYTHON_INSTALL_REGISTRY
        $env:UV_PYTHON_INSTALL_REGISTRY = 'false'
        New-Item -ItemType Directory -Force -Path $env:TMPDIR | Out-Null
        & $Action
    } finally {
        foreach ($name in $previousStorageEnv.Keys) {
            [Environment]::SetEnvironmentVariable($name, $previousStorageEnv[$name], 'Process')
        }
    }
}
