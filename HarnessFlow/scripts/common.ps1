# Shared helpers for HarnessFlow PowerShell scripts.

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Get-HarnessFlowRoot {
    return (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
}

function Import-HarnessFlowConfig {
    $root = Get-HarnessFlowRoot
    $example = Join-Path $root 'config.example.ps1'
    $local = Join-Path $root 'config.local.ps1'
    if (Test-Path $local) {
        . $local
    }
    else {
        . $example
    }
    if (-not $Config) {
        throw 'Config not loaded. Ensure config.example.ps1 or config.local.ps1 sets $Config.'
    }
    return $Config
}

function New-RunId {
    return (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + ([guid]::NewGuid().ToString('N').Substring(0, 8))
}

function Get-WorkspacePath {
    param(
        [Parameter(Mandatory)] [hashtable] $Config,
        [Parameter(Mandatory)] [string] $RunId
    )
    return Join-Path $Config.WorkspacesRoot $RunId
}

function New-WorkspaceLayout {
    param(
        [Parameter(Mandatory)] [string] $Workspace
    )
    foreach ($name in @('delivery', 'repo', 'artifacts', 'logs')) {
        $null = New-Item -ItemType Directory -Force -Path (Join-Path $Workspace $name)
    }
}

function Get-StatePath {
    param([Parameter(Mandatory)] [string] $Workspace)
    return Join-Path $Workspace 'state.json'
}

function Read-FlowState {
    param([Parameter(Mandatory)] [string] $Workspace)
    $path = Get-StatePath $Workspace
    if (-not (Test-Path $path)) {
        throw "state.json not found: $path"
    }
    return Get-Content -Raw -Path $path | ConvertFrom-Json
}

function Write-FlowState {
    param(
        [Parameter(Mandatory)] [string] $Workspace,
        [Parameter(Mandatory)] $State
    )
    $path = Get-StatePath $Workspace
    $json = $State | ConvertTo-Json -Depth 8
    Set-Content -Path $path -Value $json -Encoding UTF8
}

function Update-FlowState {
    param(
        [Parameter(Mandatory)] [string] $Workspace,
        [Parameter(Mandatory)] [scriptblock] $Mutator,
        [string] $Note = ''
    )
    $state = Read-FlowState $Workspace
    & $Mutator $state
    if ($Note) {
        if (-not $state.history) { $state | Add-Member -NotePropertyName history -NotePropertyValue @() -Force }
        $entry = [pscustomobject]@{
            at   = (Get-Date).ToUniversalTime().ToString('o')
            note = $Note
            stage = $state.stage
        }
        $state.history = @($state.history) + @($entry)
    }
    $state.updated_at = (Get-Date).ToUniversalTime().ToString('o')
    Write-FlowState $Workspace $state
    return $state
}

function Resolve-ActiveWorkspace {
    param(
        [Parameter(Mandatory)] [hashtable] $Config,
        [string] $RunId
    )
    if ($RunId) {
        $ws = Get-WorkspacePath $Config $RunId
        if (-not (Test-Path $ws)) { throw "workspace not found: $ws" }
        return $ws
    }
    $pointer = Join-Path $Config.WorkspacesRoot 'CURRENT'
    if (-not (Test-Path $pointer)) {
        throw 'No active run. Pass -RunId or run: harnessflow.ps1 init'
    }
    $id = (Get-Content -Raw $pointer).Trim()
    $ws = Get-WorkspacePath $Config $id
    if (-not (Test-Path $ws)) { throw "CURRENT points to missing workspace: $ws" }
    return $ws
}

function Set-ActiveRun {
    param(
        [Parameter(Mandatory)] [hashtable] $Config,
        [Parameter(Mandatory)] [string] $RunId
    )
    $null = New-Item -ItemType Directory -Force -Path $Config.WorkspacesRoot
    Set-Content -Path (Join-Path $Config.WorkspacesRoot 'CURRENT') -Value $RunId -Encoding ASCII
}

function Invoke-LoggedCommand {
    param(
        [Parameter(Mandatory)] [string] $Workspace,
        [Parameter(Mandatory)] [string] $Name,
        [Parameter(Mandatory)] [string] $FilePath,
        [string[]] $ArgumentList = @(),
        [string] $WorkingDirectory = ''
    )
    $logDir = Join-Path $Workspace 'logs'
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
    $log = Join-Path $logDir "$stamp-$Name.log"
    $cmdLine = if ($ArgumentList.Count) { "$FilePath $($ArgumentList -join ' ')" } else { $FilePath }
    "CMD: $cmdLine" | Set-Content -Path $log -Encoding UTF8
    "CWD: $(if ($WorkingDirectory) { $WorkingDirectory } else { (Get-Location).Path })" | Add-Content -Path $log

    $psi = @{
        FilePath               = $FilePath
        ArgumentList           = $ArgumentList
        RedirectStandardOutput = $log + '.stdout'
        RedirectStandardError  = $log + '.stderr'
        PassThru               = $true
        NoNewWindow            = $true
    }
    if ($WorkingDirectory) { $psi.WorkingDirectory = $WorkingDirectory }

    $proc = Start-Process @psi
    Wait-Process -InputObject $proc
    Get-Content "$log.stdout" -ErrorAction SilentlyContinue | Add-Content $log
    Get-Content "$log.stderr" -ErrorAction SilentlyContinue | Add-Content $log
    "EXIT: $($proc.ExitCode)" | Add-Content $log

    return [pscustomobject]@{
        ExitCode = $proc.ExitCode
        LogPath  = $log
        StdOut   = (Get-Content -Raw "$log.stdout" -ErrorAction SilentlyContinue)
        StdErr   = (Get-Content -Raw "$log.stderr" -ErrorAction SilentlyContinue)
    }
}

function Get-CodingAgentCommand {
    param([Parameter(Mandatory)] [hashtable] $Config)
    if (-not (Test-Path $Config.CodingAgentExe)) {
        throw "coding-agent not found: $($Config.CodingAgentExe). Install coding-harness-1base venv first."
    }
    return $Config.CodingAgentExe
}

function Get-AuditHarnessInvocation {
    param([Parameter(Mandatory)] [hashtable] $Config)
    if ($Config.AuditHarnessExe -and (Test-Path $Config.AuditHarnessExe)) {
        return @{ FilePath = $Config.AuditHarnessExe; PrefixArgs = @(); WorkingDirectory = '' }
    }
    $dir = $Config.AuditHarnessDir
    if (-not (Test-Path $dir)) {
        throw "audit-harness dir not found: $dir"
    }
    $venvPy = Join-Path $dir '.venv\Scripts\python.exe'
    $python = if (Test-Path $venvPy) { $venvPy } else { $Config.AuditPython }
    return @{
        FilePath         = $python
        PrefixArgs       = @('-m', 'app.cli.main')
        WorkingDirectory = $dir
    }
}

function Get-RequirementText {
    param([Parameter(Mandatory)] [string] $Workspace)
    $delivery = Join-Path $Workspace 'delivery'
    $prompts = Join-Path $delivery 'Prompts.md'
    $prd = Join-Path $delivery 'PRD.md'
    if (Test-Path $prompts) {
        return (Get-Content -Raw -Path $prompts).Trim()
    }
    if (Test-Path $prd) {
        return (Get-Content -Raw -Path $prd).Trim()
    }
    throw "No Prompts.md or PRD.md under $delivery. Run import-delivery or export-prd first."
}

function Sync-DeliveryMemory {
    param([Parameter(Mandatory)] [string] $Workspace)
    $repo = Join-Path $Workspace 'repo'
    $memDir = Join-Path $repo '.coding-agent'
    $null = New-Item -ItemType Directory -Force -Path $memDir
    $parts = @()
    foreach ($name in @('PRD.md', 'API-Docs.md', 'Prompts.md', 'quality-report.md', 'README.md')) {
        $src = Join-Path $Workspace "delivery\$name"
        if (Test-Path $src) {
            $parts += "--- $name ---"
            $parts += (Get-Content -Raw $src).Trim()
            $parts += ''
        }
    }
    if ($parts.Count -eq 0) { return }
    Set-Content -Path (Join-Path $memDir 'memory.md') -Value ($parts -join "`n") -Encoding UTF8
}

function Find-LatestAuditReport {
    param([Parameter(Mandatory)] [string] $Repo)
    $reportsRoot = Join-Path $Repo '.audit-harness\reports'
    if (-not (Test-Path $reportsRoot)) { return $null }
    $md = Get-ChildItem -Path $reportsRoot -Recurse -Filter 'report.md' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ($md) { return $md.FullName }
    $json = Get-ChildItem -Path $reportsRoot -Recurse -Filter 'report.json' -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
    if ($json) { return $json.FullName }
    return $null
}

function Write-HostStage {
    param([string] $Message)
    Write-Host ""
    Write-Host "=== HarnessFlow: $Message ===" -ForegroundColor Cyan
}
