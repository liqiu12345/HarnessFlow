# Copy to config.local.ps1 and adjust paths.
# HarnessFlow only orchestrates; it never reimplements the three harnesses.

$ErrorActionPreference = 'Stop'

# Parent of harnessprd / coding-harness-1base / audit-harness2
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

$Config = [ordered]@{
    ProjectRoot = $ProjectRoot

    # --- harnessPRD ---
    PrdApiBase      = 'http://127.0.0.1:8000'
    PrdUsername     = 'admin'
    # Prefer secrets.local.ps1 for password; this is only a fallback for local demo.
    PrdPassword     = 'admin123'

    # --- coding-harness ---
    CodingAgentExe  = Join-Path $ProjectRoot 'coding-harness-1base\.venv\Scripts\coding-agent.exe'
    CodingExecutor  = 'codex'
    # Extra args appended after create/update (optional)
    CodingExtraArgs = @()

    # --- audit-harness (prefer v2) ---
    # If AuditHarnessExe is empty, falls back to: python -m app.cli.main in AuditHarnessDir
    AuditHarnessDir = Join-Path $ProjectRoot 'audit-harness2\audit-harness'
    AuditHarnessExe = ''
    AuditPython     = 'python'
    AuditExtraArgs  = @('--no-browser')

    # --- workspace layout ---
    WorkspacesRoot  = Join-Path $PSScriptRoot 'workspaces'
}

if (Test-Path (Join-Path $PSScriptRoot 'secrets.local.ps1')) {
    . (Join-Path $PSScriptRoot 'secrets.local.ps1')
}
