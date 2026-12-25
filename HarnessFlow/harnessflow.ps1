<#
.SYNOPSIS
  HarnessFlow — thin local orchestrator for harnessPRD → coding-harness → audit-harness.

.DESCRIPTION
  Does NOT reimplement any harness. Only manages workspace paths, stage state, and CLI calls.
  Human gates: confirm-baseline, confirm-gate.

.EXAMPLE
  .\harnessflow.ps1 doctor
  .\harnessflow.ps1 init -Name demo
  .\harnessflow.ps1 import-delivery -Zip ..\path\to\delivery.zip
  .\harnessflow.ps1 confirm-baseline
  .\harnessflow.ps1 code-create
  .\harnessflow.ps1 audit-run
  .\harnessflow.ps1 confirm-gate -Decision fail
  .\harnessflow.ps1 code-fix
  .\harnessflow.ps1 status
#>

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet(
        'doctor', 'init', 'import-delivery', 'export-prd',
        'confirm-baseline', 'code-create', 'audit-run',
        'confirm-gate', 'code-fix', 'status', 'open', 'help'
    )]
    [string] $Command = 'help',

    [string] $RunId,
    [string] $Name,
    [string] $Zip,
    [string] $SessionId,
    [string] $Requirement,
    [ValidateSet('pass', 'fail', 'inconclusive', 'accept-risk')]
    [string] $Decision,
    [string] $AuditReport,
    [switch] $PassThruArgs,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]] $Rest
)

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
. (Join-Path $ScriptDir 'scripts\common.ps1')
$Config = Import-HarnessFlowConfig

function Show-Help {
    @"
HarnessFlow — connect harnessPRD / coding-harness / audit-harness without merging them.

Usage:
  .\harnessflow.ps1 <command> [options]

Commands:
  doctor              Check CLI paths and config
  init [-Name x]      Create workspaces/<run-id>/{delivery,repo,artifacts}
  import-delivery -Zip <path.zip>
                      Unzip harnessPRD delivery package into delivery/
  export-prd -SessionId <id>
                      Login to harnessPRD API and download export-delivery ZIP
  confirm-baseline    Human gate: mark PRD baseline confirmed
  code-create         coding-agent create --path repo (uses Prompts.md / -Requirement)
  audit-run           audit-harness run --repo repo (native args after --)
  confirm-gate -Decision pass|fail|inconclusive|accept-risk
                      Human gate after audit
  code-fix           coding-agent update --update-mode audit-report
  status              Show state.json + key paths
  open                Open workspace folder in Explorer

Tips:
  Active run is stored in workspaces/CURRENT. Pass -RunId to override.
  Extra native CLI args: put them after --   e.g.
    .\harnessflow.ps1 code-create -- --executor claude --max-tasks 3
    .\harnessflow.ps1 audit-run -- --detach --timeout 1200
"@ | Write-Host
}

function Invoke-Doctor {
    Write-HostStage 'doctor'
    Write-Host "ProjectRoot: $($Config.ProjectRoot)"
    Write-Host "Workspaces:  $($Config.WorkspacesRoot)"
    Write-Host "PRD API:     $($Config.PrdApiBase)"

    $ok = $true
    if (Test-Path $Config.CodingAgentExe) {
        Write-Host "[OK] coding-agent: $($Config.CodingAgentExe)" -ForegroundColor Green
    }
    else {
        Write-Host "[MISSING] coding-agent: $($Config.CodingAgentExe)" -ForegroundColor Yellow
        $ok = $false
    }

    try {
        $audit = Get-AuditHarnessInvocation $Config
        Write-Host "[INFO] audit invoke: $($audit.FilePath) $($audit.PrefixArgs -join ' ')"
        Write-Host "[OK] audit-harness entry resolved" -ForegroundColor Green
    }
    catch {
        Write-Host "[MISSING] audit-harness: $_" -ForegroundColor Yellow
        $ok = $false
    }

    foreach ($rel in @('harnessprd', 'coding-harness-1base', 'audit-harness2\audit-harness')) {
        $p = Join-Path $Config.ProjectRoot $rel
        if (Test-Path $p) {
            Write-Host "[OK] $rel" -ForegroundColor Green
        }
        else {
            Write-Host "[MISSING] $rel ($p)" -ForegroundColor Yellow
            $ok = $false
        }
    }

    try {
        $null = Invoke-RestMethod -Uri ($Config.PrdApiBase.TrimEnd('/') + '/docs') -Method Get -TimeoutSec 3
        Write-Host "[OK] harnessPRD API reachable" -ForegroundColor Green
    }
    catch {
        Write-Host "[WARN] harnessPRD API not reachable at $($Config.PrdApiBase) (start it when using export-prd)" -ForegroundColor Yellow
    }

    if (-not $ok) {
        Write-Host "Doctor found issues. Fix paths in config.local.ps1." -ForegroundColor Yellow
        exit 1
    }
    Write-Host "Doctor passed." -ForegroundColor Green
}

function Invoke-Init {
    $id = if ($RunId) { $RunId } else { New-RunId }
    if ($Name) { $id = "$(Get-Date -Format 'yyyyMMdd-HHmmss')-$Name" }
    $ws = Get-WorkspacePath $Config $id
    if (Test-Path $ws) { throw "workspace already exists: $ws" }
    New-WorkspaceLayout $ws
    Set-ActiveRun $Config $id

    $state = [pscustomobject]@{
        run_id     = $id
        name       = $Name
        stage      = 'idle'
        created_at = (Get-Date).ToUniversalTime().ToString('o')
        updated_at = (Get-Date).ToUniversalTime().ToString('o')
        paths      = [pscustomobject]@{
            workspace = $ws
            delivery  = Join-Path $ws 'delivery'
            repo      = Join-Path $ws 'repo'
            artifacts = Join-Path $ws 'artifacts'
            logs      = Join-Path $ws 'logs'
        }
        ids        = [pscustomobject]@{
            session_id    = $null
            coding_run_id = $null
            audit_id      = $null
        }
        gates      = [pscustomobject]@{
            prd_baseline_confirmed = $false
            audit_decision         = $null
        }
        history    = @()
    }
    Write-FlowState $ws $state
    Write-HostStage "init → $id"
    Write-Host "Workspace: $ws"
    Write-Host "Next: import-delivery -Zip <delivery.zip>  OR  export-prd -SessionId <id>"
}

function Invoke-ImportDelivery {
    if (-not $Zip) { throw 'import-delivery requires -Zip <path-to-delivery.zip>' }
    if (-not (Test-Path $Zip)) { throw "ZIP not found: $Zip" }
    $ws = Resolve-ActiveWorkspace $Config $RunId
    $dest = Join-Path $ws 'delivery'
    Get-ChildItem $dest -Force | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    $null = New-Item -ItemType Directory -Force -Path $dest
    Expand-Archive -Path $Zip -DestinationPath $dest -Force

    # Some ZIPs nest a single top folder — flatten one level if needed.
    $children = Get-ChildItem $dest
    if ($children.Count -eq 1 -and $children[0].PSIsContainer) {
        $inner = $children[0].FullName
        Get-ChildItem $inner | Move-Item -Destination $dest -Force
        Remove-Item $inner -Recurse -Force
    }

    Copy-Item $Zip (Join-Path $ws 'artifacts\delivery.zip') -Force
    Sync-DeliveryMemory $ws

    Update-FlowState $ws {
        param($s)
        $s.stage = 'delivery_ready'
        $s.gates.prd_baseline_confirmed = $false
    } -Note "imported delivery from $Zip" | Out-Null

    Write-HostStage 'import-delivery'
    Write-Host "Unpacked into: $dest"
    Get-ChildItem $dest | ForEach-Object { Write-Host ("  - " + $_.Name) }
    Write-Host "Next: confirm-baseline  (human gate — do not skip lightly)"
}

function Invoke-ExportPrd {
    if (-not $SessionId) { throw 'export-prd requires -SessionId' }
    $ws = Resolve-ActiveWorkspace $Config $RunId
    Write-HostStage "export-prd session=$SessionId"

    $base = $Config.PrdApiBase.TrimEnd('/')
    $loginBody = @{ username = $Config.PrdUsername; password = $Config.PrdPassword } | ConvertTo-Json
    $tokenResp = Invoke-RestMethod -Method Post -Uri "$base/api/auth/login" `
        -ContentType 'application/json' -Body $loginBody
    $token = $tokenResp.access_token
    if (-not $token) { throw 'login succeeded but access_token missing' }

    $zipPath = Join-Path $ws 'artifacts\delivery-download.zip'
    $headers = @{ Authorization = "Bearer $token" }
    Invoke-WebRequest -Method Get -Uri "$base/api/session/$SessionId/export-delivery" `
        -Headers $headers -OutFile $zipPath

    Update-FlowState $ws {
        param($s)
        $s.ids.session_id = $SessionId
    } -Note "exported PRD session $SessionId" | Out-Null

    $script:Zip = $zipPath
    Invoke-ImportDelivery
}

function Invoke-ConfirmBaseline {
    $ws = Resolve-ActiveWorkspace $Config $RunId
    $delivery = Join-Path $ws 'delivery'
    if (-not (Get-ChildItem $delivery -ErrorAction SilentlyContinue)) {
        throw 'delivery/ is empty. import-delivery or export-prd first.'
    }
    Update-FlowState $ws {
        param($s)
        $s.gates.prd_baseline_confirmed = $true
        $s.stage = 'baseline_confirmed'
    } -Note 'human confirmed PRD baseline' | Out-Null
    Write-HostStage 'confirm-baseline'
    Write-Host "Baseline marked confirmed for $(Split-Path $ws -Leaf)"
    Write-Host "Next: code-create"
}

function Invoke-CodeCreate {
    $ws = Resolve-ActiveWorkspace $Config $RunId
    $state = Read-FlowState $ws
    if (-not $state.gates.prd_baseline_confirmed) {
        throw 'PRD baseline not confirmed. Run confirm-baseline first (human gate).'
    }

    $repo = Join-Path $ws 'repo'
    Sync-DeliveryMemory $ws
    $req = if ($Requirement) { $Requirement } else { Get-RequirementText $ws }
    if (-not $req) { throw 'empty requirement' }

    # Persist requirement used for this create
    Set-Content -Path (Join-Path $ws 'artifacts\requirement.txt') -Value $req -Encoding UTF8

    $exe = Get-CodingAgentCommand $Config
    $cliArgs = @(
        'create',
        '--path', $repo,
        '--requirement', $req,
        '--executor', $Config.CodingExecutor
    ) + @($Config.CodingExtraArgs) + @($Rest)

    Write-HostStage 'code-create'
    Write-Host "Repo: $repo"
    $result = Invoke-LoggedCommand -Workspace $ws -Name 'code-create' -FilePath $exe -ArgumentList $cliArgs
    Write-Host "Log: $($result.LogPath)"
    Write-Host "Exit: $($result.ExitCode)"

    $runMatch = [regex]::Match("$($result.StdOut)`n$($result.StdErr)", 'Run ID:\s*([0-9a-fA-F-]{36})')
    $codingRunId = if ($runMatch.Success) { $runMatch.Groups[1].Value } else { $null }

    Update-FlowState $ws {
        param($s)
        $s.stage = if ($result.ExitCode -eq 0) { 'coded' } else { 'code_failed' }
        if ($codingRunId) { $s.ids.coding_run_id = $codingRunId }
    } -Note "code-create exit=$($result.ExitCode)" | Out-Null

    if ($result.ExitCode -ne 0) {
        Write-Host "coding-agent failed. Inspect log and repo, then retry or fix manually." -ForegroundColor Red
        exit $result.ExitCode
    }
    Write-Host "Next: audit-run"
}

function Invoke-AuditRun {
    $ws = Resolve-ActiveWorkspace $Config $RunId
    $repo = Join-Path $ws 'repo'
    if (-not (Get-ChildItem $repo -Force -ErrorAction SilentlyContinue)) {
        throw "repo/ is empty. Run code-create first: $repo"
    }

    # Ensure git repo exists (audit-harness expects commits)
    if (-not (Test-Path (Join-Path $repo '.git'))) {
        Write-Host "Initializing git in repo (audit-harness requires a commit)..." -ForegroundColor Yellow
        Push-Location $repo
        try {
            git init | Out-Null
            git add -A
            $env:GIT_AUTHOR_NAME = 'HarnessFlow'
            $env:GIT_AUTHOR_EMAIL = 'harnessflow@local'
            $env:GIT_COMMITTER_NAME = $env:GIT_AUTHOR_NAME
            $env:GIT_COMMITTER_EMAIL = $env:GIT_AUTHOR_EMAIL
            git commit -m 'chore: harnessflow initial snapshot' --allow-empty | Out-Null
            # Prefer real content commit if files exist
            git add -A
            git commit -m 'chore: harnessflow snapshot after coding' 2>$null | Out-Null
        }
        finally {
            Pop-Location
        }
    }

    $inv = Get-AuditHarnessInvocation $Config
    $cliArgs = @($inv.PrefixArgs) + @('run', '--repo', $repo) + @($Config.AuditExtraArgs) + @($Rest)

    Write-HostStage 'audit-run'
    $result = Invoke-LoggedCommand -Workspace $ws -Name 'audit-run' `
        -FilePath $inv.FilePath -ArgumentList $cliArgs -WorkingDirectory $inv.WorkingDirectory
    Write-Host "Log: $($result.LogPath)"
    Write-Host "Exit: $($result.ExitCode)"

    $report = Find-LatestAuditReport $repo
    if ($report) {
        $ext = [IO.Path]::GetExtension($report)
        $artifact = Join-Path $ws ("artifacts\audit-report$ext")
        Copy-Item $report $artifact -Force
        Write-Host "Report copied to: $artifact"
    }
    else {
        Write-Host "No report.md/json found yet under .audit-harness/reports (interactive audit may still be running)." -ForegroundColor Yellow
    }

    $auditIdMatch = [regex]::Match("$($result.StdOut)`n$($result.StdErr)", 'audit[_ ]?id[:\s]+([0-9a-fA-F-]{8,})', 'IgnoreCase')
    Update-FlowState $ws {
        param($s)
        $s.stage = 'await_gate'
        $s.gates.audit_decision = $null
        if ($auditIdMatch.Success) { $s.ids.audit_id = $auditIdMatch.Groups[1].Value }
    } -Note "audit-run exit=$($result.ExitCode)" | Out-Null

    Write-Host "Next: confirm-gate -Decision pass|fail|inconclusive|accept-risk"
    if ($result.ExitCode -ne 0) { exit $result.ExitCode }
}

function Invoke-ConfirmGate {
    if (-not $Decision) { throw 'confirm-gate requires -Decision pass|fail|inconclusive|accept-risk' }
    $ws = Resolve-ActiveWorkspace $Config $RunId
    Update-FlowState $ws {
        param($s)
        $s.gates.audit_decision = $Decision
        $s.stage = switch ($Decision) {
            'pass' { 'done' }
            'accept-risk' { 'done' }
            'fail' { 'gate_failed' }
            'inconclusive' { 'gate_inconclusive' }
        }
    } -Note "human gate decision=$Decision" | Out-Null
    Write-HostStage "confirm-gate → $Decision"
    switch ($Decision) {
        'fail' { Write-Host 'Next: code-fix  (then audit-run again)' }
        'inconclusive' { Write-Host 'Next: fix evidence/env manually, then audit-run again (do not blind-fix)' }
        default { Write-Host 'Pipeline done for this run.' }
    }
}

function Invoke-CodeFix {
    $ws = Resolve-ActiveWorkspace $Config $RunId
    $state = Read-FlowState $ws
    if ($state.gates.audit_decision -ne 'fail') {
        throw "code-fix expects confirm-gate -Decision fail (current=$($state.gates.audit_decision))"
    }

    $repo = Join-Path $ws 'repo'
    $report = $AuditReport
    if (-not $report) {
        $candidate = Join-Path $ws 'artifacts\audit-report.md'
        if (Test-Path $candidate) { $report = $candidate }
        else {
            $candidateJson = Join-Path $ws 'artifacts\audit-report.json'
            if (Test-Path $candidateJson) { $report = $candidateJson }
            else { $report = Find-LatestAuditReport $repo }
        }
    }
    if (-not $report -or -not (Test-Path $report)) {
        throw 'audit report not found. Pass -AuditReport or re-run audit-run.'
    }

    $exe = Get-CodingAgentCommand $Config
    $req = if ($Requirement) { $Requirement } else { '优先修复审计报告中的高风险与阻断项，保持现有行为可验收。' }
    $cliArgs = @(
        'update',
        '--path', $repo,
        '--update-mode', 'audit-report',
        '--audit-report', $report,
        '--requirement', $req,
        '--executor', $Config.CodingExecutor
    ) + @($Config.CodingExtraArgs) + @($Rest)

    Write-HostStage 'code-fix'
    Write-Host "Using report: $report"
    $result = Invoke-LoggedCommand -Workspace $ws -Name 'code-fix' -FilePath $exe -ArgumentList $cliArgs
    Write-Host "Log: $($result.LogPath)"
    Write-Host "Exit: $($result.ExitCode)"

    $runMatch = [regex]::Match("$($result.StdOut)`n$($result.StdErr)", 'Run ID:\s*([0-9a-fA-F-]{36})')
    Update-FlowState $ws {
        param($s)
        $s.stage = if ($result.ExitCode -eq 0) { 'fixed' } else { 'fix_failed' }
        if ($runMatch.Success) { $s.ids.coding_run_id = $runMatch.Groups[1].Value }
        $s.gates.audit_decision = $null
    } -Note "code-fix exit=$($result.ExitCode)" | Out-Null

    if ($result.ExitCode -ne 0) { exit $result.ExitCode }
    Write-Host 'Next: audit-run  (then confirm-gate again)'
}

function Invoke-Status {
    $ws = Resolve-ActiveWorkspace $Config $RunId
    $state = Read-FlowState $ws
    Write-HostStage "status → $($state.run_id)"
    $state | ConvertTo-Json -Depth 8 | Write-Host
    Write-Host ""
    Write-Host "delivery files:"
    Get-ChildItem (Join-Path $ws 'delivery') -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ("  " + $_.Name) }
    Write-Host "repo exists: $(Test-Path (Join-Path $ws 'repo'))"
    $report = Find-LatestAuditReport (Join-Path $ws 'repo')
    if ($report) { Write-Host "latest audit report: $report" }
}

function Invoke-Open {
    $ws = Resolve-ActiveWorkspace $Config $RunId
    Start-Process explorer.exe $ws
}

switch ($Command) {
    'help' { Show-Help }
    'doctor' { Invoke-Doctor }
    'init' { Invoke-Init }
    'import-delivery' { Invoke-ImportDelivery }
    'export-prd' { Invoke-ExportPrd }
    'confirm-baseline' { Invoke-ConfirmBaseline }
    'code-create' { Invoke-CodeCreate }
    'audit-run' { Invoke-AuditRun }
    'confirm-gate' { Invoke-ConfirmGate }
    'code-fix' { Invoke-CodeFix }
    'status' { Invoke-Status }
    'open' { Invoke-Open }
    default { Show-Help; exit 1 }
}
