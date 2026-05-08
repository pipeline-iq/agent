# bootstrap-windows.ps1 — Self-provisioning bootstrap for Windows ingestor nodes
#
# Installs ingestor-agent as a Windows service (NSSM) via Ansible + WinRM.
# Can be run locally on the target Windows host or from a control node.
#
# Usage (local, run as Administrator):
#   .\bootstrap-windows.ps1
#   .\bootstrap-windows.ps1 -RegistryUrl "https://registry.yourfacility.com"
#   .\bootstrap-windows.ps1 -DryRun
#
# Requirements:
#   - Windows 10 / Server 2019+ 
#   - PowerShell 5.1+
#   - Python 3.11+ (or Chocolatey for auto-install)
#   - Run as Administrator

param(
    [string]$RegistryUrl    = "",
    [string]$SiteName       = "",
    [string]$McpApiKey      = "",
    [string]$AnthropicKey   = "",
    [switch]$DryRun         = $false,
    [switch]$SkipPython     = $false
)

$ErrorActionPreference = "Stop"
$LogFile = "C:\PipelineIQ\bootstrap.log"
New-Item -ItemType Directory -Force -Path "C:\PipelineIQ" | Out-Null

function Write-Log {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$ts  $Message" | Tee-Object -FilePath $LogFile -Append
}

Write-Log "═══════════════════════════════════════════════════"
Write-Log "  Pipeline-IQ Ingestor Bootstrap (Windows / NSSM)"
Write-Log "  Host: $env:COMPUTERNAME"
Write-Log "═══════════════════════════════════════════════════"

# ── Ensure running as Administrator ───────────────────────────────────────────
$currentPrincipal = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Log "❌  Must run as Administrator. Re-run from an elevated PowerShell prompt."
    exit 1
}

# ── Chocolatey ────────────────────────────────────────────────────────────────
if (-not (Get-Command choco -ErrorAction SilentlyContinue)) {
    Write-Log "--- Installing Chocolatey..."
    Set-ExecutionPolicy Bypass -Scope Process -Force
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.ServicePointManager]::SecurityProtocol -bor 3072
    Invoke-Expression ((New-Object System.Net.WebClient).DownloadString('https://community.chocolatey.org/install.ps1'))
    $env:PATH += ";$env:ALLUSERSPROFILE\chocolatey\bin"
}

# ── Python ────────────────────────────────────────────────────────────────────
if (-not $SkipPython) {
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Write-Log "--- Installing Python 3.11..."
        choco install python311 -y --no-progress
        $env:PATH += ";C:\Python311;C:\Python311\Scripts"
        refreshenv
    } else {
        Write-Log "--- Python found: $(python --version)"
    }
}

# ── NSSM ──────────────────────────────────────────────────────────────────────
if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) {
    Write-Log "--- Installing NSSM..."
    choco install nssm -y --no-progress
    refreshenv
}

# ── Ansible (via pip in WSL or Python) ───────────────────────────────────────
# For Windows, we use ansible-playbook via WSL if available, otherwise
# run the PowerShell NSSM install script directly.

$wslAvailable = $null -ne (Get-Command wsl -ErrorAction SilentlyContinue)

if ($wslAvailable) {
    Write-Log "--- WSL detected — running Ansible via WSL..."
    $ansibleArgs = @(
        "bash", "-c",
        "pip3 install --quiet ansible && cd /mnt/c/PipelineIQ/ingestor-agent/ansible && ansible-playbook playbooks/ingestor.yml -i 'localhost,' --connection=local --extra-vars 'registry_url=$RegistryUrl agent_id=ingestor-$env:COMPUTERNAME' --tags deploy"
    )
    wsl @ansibleArgs
} else {
    Write-Log "--- WSL not available — running NSSM install script directly..."
    
    # ── Install directory ──────────────────────────────────────────────────────
    $InstallDir = "C:\PipelineIQ\ingestor-agent"
    $VenvDir    = "$InstallDir\venv"
    $DataDir    = "$InstallDir\data"
    $LogDir     = "$InstallDir\logs"

    New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir, $LogDir | Out-Null

    # ── Copy source ────────────────────────────────────────────────────────────
    $ScriptRoot = Split-Path -Parent $PSCommandPath
    $SourceDir  = Split-Path -Parent $ScriptRoot
    Write-Log "--- Copying source from $SourceDir to $InstallDir..."
    Copy-Item -Recurse -Force "$SourceDir\*" $InstallDir

    # ── Virtualenv + deps ─────────────────────────────────────────────────────
    Write-Log "--- Creating Python virtualenv..."
    python -m venv $VenvDir
    & "$VenvDir\Scripts\pip.exe" install -r "$InstallDir\requirements.txt" --quiet
    & "$VenvDir\Scripts\pip.exe" install -e $InstallDir --quiet

    # ── .env file ─────────────────────────────────────────────────────────────
    if ([string]::IsNullOrEmpty($RegistryUrl)) {
        $RegistryUrl = Read-Host "  Pipeline-IQ Registry URL (e.g. https://registry.yourfacility.com)"
    }
    $EnvContent = @"
AGENT_ID=ingestor-$env:COMPUTERNAME
REGISTRY_URL=$RegistryUrl
MCP_API_KEY=$McpApiKey
ANTHROPIC_API_KEY=$AnthropicKey
HTTP_PORT=8300
DB_PATH=$DataDir\ingestor.db
LOG_LEVEL=info
RUN_INTERVAL_SECONDS=60
ENABLED_COLLECTORS=file,metrics
"@
    $EnvContent | Set-Content -Path "$InstallDir\.env" -Encoding UTF8
    Write-Log "--- .env written"

    if ($DryRun) {
        Write-Log "--- Dry-run: skipping NSSM service install."
    } else {
        # ── NSSM service install ───────────────────────────────────────────────
        Write-Log "--- Installing NSSM service PipelineIQIngestor..."
        & "$InstallDir\install-service.ps1"
    }
}

# ── State file ────────────────────────────────────────────────────────────────
$StateFile = "C:\PipelineIQ\ingestor-state.json"
@{
    platform       = "windows"
    site_name      = if ($SiteName) { $SiteName } else { $env:COMPUTERNAME }
    registry_url   = $RegistryUrl
    bootstrapped_at= (Get-Date -Format "yyyy-MM-ddTHH:mm:ssZ")
    hostname       = $env:COMPUTERNAME
} | ConvertTo-Json | Set-Content -Path $StateFile

Write-Log ""
Write-Log "═══════════════════════════════════════════════════"
Write-Log "  ✅ Ingestor bootstrap complete (Windows)"
Write-Log ""
Write-Log "  Registry: $RegistryUrl"
Write-Log "  Service:  PipelineIQIngestor"
Write-Log ""
Write-Log "  Status:   Get-Service -Name PipelineIQIngestor"
Write-Log "  Logs:     Get-Content C:\PipelineIQ\ingestor-agent\logs\ingestor-stdout.log -Wait"
Write-Log "  Health:   Invoke-RestMethod http://localhost:8300/health"
Write-Log "═══════════════════════════════════════════════════"
