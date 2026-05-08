# install.ps1 — Pipeline-IQ Ingestor Agent one-line installer (Windows)
#
# Run as Administrator in PowerShell:
#
#   iwr -useb https://raw.githubusercontent.com/pipeline-iq/agent/main/install.ps1 | iex
#
# With options:
#   $env:REGISTRY_URL="https://registry.yourfacility.com"
#   $env:MCP_API_KEY="secret"
#   iwr -useb .../install.ps1 | iex
#
# Options (env vars or params):
#   REGISTRY_URL        Pipeline-IQ registry endpoint  (required)
#   MCP_API_KEY         MCP server API key             (optional)
#   ANTHROPIC_API_KEY   Claude API key                 (optional)
#   AGENT_ID            Override agent ID              (default: hostname)
#   HTTP_PORT           HTTP API port                  (default: 8300)
#   REINSTALL           Set to 1 to force reinstall

param(
    [string]$RegistryUrl       = $env:REGISTRY_URL,
    [string]$McpApiKey         = $env:MCP_API_KEY,
    [string]$AnthropicApiKey   = $env:ANTHROPIC_API_KEY,
    [string]$AgentId           = $env:AGENT_ID,
    [int]   $HttpPort          = $(if ($env:HTTP_PORT) { [int]$env:HTTP_PORT } else { 8300 }),
    [string]$LogLevel          = $(if ($env:LOG_LEVEL) { $env:LOG_LEVEL } else { "info" }),
    [string]$InstallDir        = "C:\PipelineIQ\pipeline-iq-agent",
    [switch]$Reinstall         = ($env:REINSTALL -eq "1")
)

$ErrorActionPreference = "Stop"

# ── Colours ───────────────────────────────────────────────────────────────────
function Write-Info    { param($m) Write-Host "  →  $m" -ForegroundColor Cyan }
function Write-Success { param($m) Write-Host "  ✓  $m" -ForegroundColor Green }
function Write-Warn    { param($m) Write-Host "  ⚠  $m" -ForegroundColor Yellow }
function Write-Die     { param($m) Write-Host "  ✗  $m" -ForegroundColor Red; exit 1 }

Write-Host ""
Write-Host "╔══════════════════════════════════════════════╗" -ForegroundColor Cyan
Write-Host "║   Pipeline-IQ  Ingestor Agent  Installer    ║" -ForegroundColor Cyan
Write-Host "╚══════════════════════════════════════════════╝" -ForegroundColor Cyan
Write-Host ""

# ── Admin check ───────────────────────────────────────────────────────────────
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Die "Please run this script as Administrator (right-click PowerShell → Run as Administrator)."
}

# ── Defaults ──────────────────────────────────────────────────────────────────
if (-not $AgentId)  { $AgentId = "ingestor-$env:COMPUTERNAME" }
$VenvDir  = "$InstallDir\venv"
$DataDir  = "$InstallDir\data"
$LogDir   = "$InstallDir\logs"
$DotEnv   = "$InstallDir\.env"
$SvcName  = "PipelineIQIngestor"

# ── Registry URL ──────────────────────────────────────────────────────────────
if (-not $RegistryUrl) {
    $RegistryUrl = Read-Host "  Pipeline-IQ Registry URL (e.g. https://registry.yourfacility.com)"
}
if (-not $RegistryUrl) { Write-Die "REGISTRY_URL is required." }

# ── Existing install check ────────────────────────────────────────────────────
if ((Test-Path "$VenvDir\Scripts\ingestor.exe") -and -not $Reinstall) {
    Write-Warn "Ingestor already installed at $InstallDir."
    Write-Warn "Re-run with -Reinstall to force reinstall, or: ingestor status"
    exit 0
}

# ── Chocolatey ────────────────────────────────────────────────────────────────
if (-not (Get-Command choco -ErrorAction SilentlyContinue)) {
    Write-Info "Installing Chocolatey..."
    Set-ExecutionPolicy Bypass -Scope Process -Force
    [System.Net.ServicePointManager]::SecurityProtocol = `
        [System.Net.ServicePointManager]::SecurityProtocol -bor 3072
    Invoke-Expression ((New-Object System.Net.WebClient).DownloadString(
        'https://community.chocolatey.org/install.ps1'))
    $env:PATH += ";$env:ALLUSERSPROFILE\chocolatey\bin"
    Write-Success "Chocolatey installed"
}

# ── Python ────────────────────────────────────────────────────────────────────
$python = $null
foreach ($candidate in @("python3.11", "python3", "python")) {
    $p = Get-Command $candidate -ErrorAction SilentlyContinue
    if ($p) {
        $ver = & $p.Source -c "import sys; print(sys.version_info >= (3,11))" 2>$null
        if ($ver -eq "True") { $python = $p.Source; break }
    }
}

if (-not $python) {
    Write-Info "Python 3.11+ not found — installing via Chocolatey..."
    choco install python311 -y --no-progress
    $env:PATH += ";C:\Python311;C:\Python311\Scripts"
    $python = "C:\Python311\python.exe"
    Write-Success "Python installed"
} else {
    Write-Success "Python: $(& $python --version)"
}

# ── Directories ───────────────────────────────────────────────────────────────
Write-Info "Creating directories..."
New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir, $LogDir | Out-Null

# ── Virtualenv ────────────────────────────────────────────────────────────────
Write-Info "Creating Python virtualenv..."
& $python -m venv $VenvDir
& "$VenvDir\Scripts\pip.exe" install --quiet --upgrade pip

# ── Install package ───────────────────────────────────────────────────────────
Write-Info "Cloning pipeline-iq-agent from source..."
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Info "Installing git via Chocolatey..."
    choco install git -y --no-progress
    $env:PATH += ";C:\Program Files\Git\cmd"
}
$SrcDir = "$InstallDir\src"
if (Test-Path $SrcDir) { Remove-Item -Recurse -Force $SrcDir }
git clone --depth 1 https://github.com/pipeline-iq/agent.git $SrcDir

Write-Info "Building and installing from source..."
& "$VenvDir\Scripts\pip.exe" install --quiet $SrcDir
Write-Success "pipeline-iq-agent installed from source"

# ── Write .env ────────────────────────────────────────────────────────────────
Write-Info "Writing configuration..."
$envContent = @"
# Pipeline-IQ Ingestor Agent — generated by install.ps1 on $(Get-Date -Format 'yyyy-MM-ddTHH:mm:ssZ')
AGENT_ID=$AgentId
REGISTRY_URL=$RegistryUrl
MCP_API_KEY=$McpApiKey
ANTHROPIC_API_KEY=$AnthropicApiKey

HTTP_PORT=$HttpPort
DB_PATH=$DataDir\ingestor.db
LOG_LEVEL=$LogLevel
RUN_INTERVAL_SECONDS=60

ENABLED_COLLECTORS=file,metrics
FILE_GLOBS=C:\Logs\*.log

CLOUDWATCH_ENABLED=false
AWS_REGION=us-west-2
"@
$envContent | Set-Content -Path $DotEnv -Encoding UTF8
Write-Success "Config written to $DotEnv"

# ── NSSM service ──────────────────────────────────────────────────────────────
if (-not (Get-Command nssm -ErrorAction SilentlyContinue)) {
    Write-Info "Installing NSSM..."
    choco install nssm -y --no-progress
    refreshenv
}

$nssm = (Get-Command nssm).Source

# Remove existing service (idempotent)
$existing = Get-Service -Name $SvcName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Info "Removing existing service..."
    & $nssm stop $SvcName confirm 2>$null | Out-Null
    & $nssm remove $SvcName confirm | Out-Null
}

Write-Info "Registering Windows service ($SvcName)..."
& $nssm install   $SvcName "$VenvDir\Scripts\ingestor.exe" start
& $nssm set       $SvcName AppDirectory      $InstallDir
& $nssm set       $SvcName DisplayName       "Pipeline-IQ Ingestor Agent"
& $nssm set       $SvcName Description       "Collects, summarises and dispatches observability data to Pipeline-IQ."
& $nssm set       $SvcName Start             SERVICE_AUTO_START
& $nssm set       $SvcName AppStdout         "$LogDir\ingestor-stdout.log"
& $nssm set       $SvcName AppStderr         "$LogDir\ingestor-stderr.log"
& $nssm set       $SvcName AppRotateFiles    1
& $nssm set       $SvcName AppRotateBytes    10485760
& $nssm set       $SvcName AppEnvironmentExtra "DOTENV_PATH=$DotEnv" "PYTHONUNBUFFERED=1"
& $nssm set       $SvcName AppExit           Default Restart
& $nssm set       $SvcName AppRestartDelay   10000

Write-Info "Starting service..."
& $nssm start $SvcName
Write-Success "Service $SvcName started"

# ── Health check ──────────────────────────────────────────────────────────────
Write-Info "Waiting for health endpoint..."
$healthy = $false
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep 2
    try {
        $r = Invoke-RestMethod "http://localhost:$HttpPort/health" -ErrorAction Stop
        if ($r.status -eq "ok") { $healthy = $true; break }
    } catch {}
}

if ($healthy) {
    Write-Success "Health check passed"
} else {
    Write-Warn "Health check timed out — check logs:"
    Write-Warn "  Get-Content $LogDir\ingestor-stderr.log -Tail 20"
}

# ── Done ──────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "╔══════════════════════════════════════════════╗" -ForegroundColor Green
Write-Host "║   ✅  Ingestor Agent installed successfully  ║" -ForegroundColor Green
Write-Host "╚══════════════════════════════════════════════╝" -ForegroundColor Green
Write-Host ""
Write-Host "  Registry : $RegistryUrl"    -ForegroundColor Cyan
Write-Host "  Agent ID : $AgentId"        -ForegroundColor Cyan
Write-Host "  Install  : $InstallDir"     -ForegroundColor Cyan
Write-Host ""
Write-Host "  Status   : Get-Service -Name $SvcName"                              -ForegroundColor Cyan
Write-Host "  Logs     : Get-Content $LogDir\ingestor-stdout.log -Wait"           -ForegroundColor Cyan
Write-Host "  Health   : Invoke-RestMethod http://localhost:$HttpPort/health"     -ForegroundColor Cyan
Write-Host "  Test run : $VenvDir\Scripts\ingestor.exe run-once"                  -ForegroundColor Cyan
Write-Host ""
