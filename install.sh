#!/usr/bin/env bash
# install.sh — Pipeline-IQ Ingestor Agent one-line installer
#
# Linux & macOS. Run as root (Linux) or with sudo (macOS).
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/pipeline-iq/agent/main/install.sh | bash
#
# With options (pass as env vars):
#   REGISTRY_URL=https://registry.yourfacility.com \
#   MCP_API_KEY=secret \
#   bash <(curl -fsSL .../install.sh)
#
# Options (env vars):
#   REGISTRY_URL          Pipeline-IQ registry endpoint  (required)
#   MCP_API_KEY           MCP server API key             (optional)
#   ANTHROPIC_API_KEY     Claude API key                 (optional)
#   AGENT_ID              Override agent ID              (default: hostname)
#   HTTP_PORT             HTTP API port                  (default: 8300)
#   LOG_LEVEL             Logging level                  (default: info)
#   INSTALL_DIR           Install path                   (default: /opt/pipeline-iq-agent)
#   DATA_DIR              Data/SQLite path               (default: /var/lib/ingestor)
#   REINSTALL             Set to 1 to force reinstall

set -euo pipefail

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${CYAN}  →  $*${NC}"; }
success() { echo -e "${GREEN}  ✓  $*${NC}"; }
warn()    { echo -e "${YELLOW}  ⚠  $*${NC}"; }
die()     { echo -e "${RED}  ✗  $*${NC}" >&2; exit 1; }

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║   Pipeline-IQ  Ingestor Agent  Installer    ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════╝${NC}"
echo ""

# ── Platform detection ────────────────────────────────────────────────────────
OS="$(uname -s)"
ARCH="$(uname -m)"
info "Platform: ${OS} / ${ARCH}"

# ── Defaults ──────────────────────────────────────────────────────────────────
INSTALL_DIR="${INSTALL_DIR:-/opt/pipeline-iq-agent}"
DATA_DIR="${DATA_DIR:-/var/lib/ingestor}"
VENV_DIR="${INSTALL_DIR}/venv"
HTTP_PORT="${HTTP_PORT:-8300}"
LOG_LEVEL="${LOG_LEVEL:-info}"
AGENT_ID="${AGENT_ID:-ingestor-$(hostname -s)}"
REGISTRY_URL="${REGISTRY_URL:-}"
MCP_API_KEY="${MCP_API_KEY:-}"
ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}"
REINSTALL="${REINSTALL:-0}"

# ── Prompt for registry URL if not set ────────────────────────────────────────
if [[ -z "${REGISTRY_URL}" ]]; then
    echo -e "${YELLOW}  Registry URL not set.${NC}"
    read -rp "  Pipeline-IQ Registry URL (e.g. https://registry.yourfacility.com): " REGISTRY_URL
fi
[[ -z "${REGISTRY_URL}" ]] && die "REGISTRY_URL is required."

# ── Root check (Linux only; macOS uses sudo inline) ───────────────────────────
if [[ "${OS}" == "Linux" ]] && [[ "${EUID}" -ne 0 ]]; then
    die "Please run as root or with: sudo bash install.sh"
fi

# ── Check existing install ────────────────────────────────────────────────────
if [[ -f "${VENV_DIR}/bin/ingestor" ]] && [[ "${REINSTALL}" != "1" ]]; then
    warn "Ingestor already installed at ${INSTALL_DIR}."
    warn "Re-run with REINSTALL=1 to force reinstall, or run: ingestor status"
    exit 0
fi

# ── Python 3.11+ ──────────────────────────────────────────────────────────────
info "Checking Python..."

PYTHON=""
for candidate in python3.11 python3.12 python3.13 python3; do
    if command -v "$candidate" &>/dev/null; then
        ver=$("$candidate" -c 'import sys; print(sys.version_info[:2])' 2>/dev/null || echo "(0, 0)")
        if "$candidate" -c 'import sys; assert sys.version_info >= (3,11)' 2>/dev/null; then
            PYTHON="$candidate"
            break
        fi
    fi
done

if [[ -z "${PYTHON}" ]]; then
    info "Python 3.11+ not found — installing..."
    if [[ "${OS}" == "Darwin" ]]; then
        if command -v brew &>/dev/null; then
            brew install python@3.11 --quiet
            PYTHON="/opt/homebrew/bin/python3.11"
            [[ ! -x "${PYTHON}" ]] && PYTHON="/usr/local/bin/python3.11"
        else
            die "Homebrew not found. Install from https://brew.sh then re-run."
        fi
    elif [[ -f /etc/debian_version ]]; then
        apt-get update -q && apt-get install -y -q python3.11 python3.11-venv python3-pip
        PYTHON=python3.11
    elif [[ -f /etc/redhat-release ]] || grep -q "Amazon Linux" /etc/os-release 2>/dev/null; then
        dnf install -y python3.11 python3.11-pip 2>/dev/null || \
        yum install -y python3.11 python3.11-pip
        PYTHON=python3.11
    else
        die "Cannot auto-install Python on this OS. Install Python 3.11+ manually and re-run."
    fi
fi
success "Python: $(${PYTHON} --version)"

# ── Create directories ────────────────────────────────────────────────────────
info "Creating directories..."
mkdir -p "${INSTALL_DIR}" "${DATA_DIR}"
if [[ "${OS}" == "Linux" ]]; then
    # Create dedicated service user
    if ! id ingestor &>/dev/null; then
        useradd --system --no-create-home --shell /sbin/nologin ingestor
        success "Created system user: ingestor"
    fi
    chown -R ingestor:ingestor "${INSTALL_DIR}" "${DATA_DIR}"
fi

# ── Virtualenv ────────────────────────────────────────────────────────────────
info "Creating Python virtualenv..."
"${PYTHON}" -m venv "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --quiet --upgrade pip

# ── Install package ───────────────────────────────────────────────────────────
info "Cloning pipeline-iq-agent from source..."
if command -v git &>/dev/null; then
    git clone --depth 1 https://github.com/pipeline-iq/agent.git "${INSTALL_DIR}/src" 2>&1 | grep -E "Cloning|done\."
else
    die "git not found. Install git and re-run."
fi

info "Building and installing from source..."
"${VENV_DIR}/bin/pip" install --quiet "${INSTALL_DIR}/src"
success "Installed: $("${VENV_DIR}/bin/ingestor" --version 2>/dev/null || echo 'pipeline-iq-agent')"

# ── Write .env ────────────────────────────────────────────────────────────────
info "Writing configuration..."
cat > "${INSTALL_DIR}/.env" << EOF
# Pipeline-IQ Ingestor Agent — generated by install.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ)
AGENT_ID=${AGENT_ID}
REGISTRY_URL=${REGISTRY_URL}
MCP_API_KEY=${MCP_API_KEY}
ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY}

HTTP_PORT=${HTTP_PORT}
DB_PATH=${DATA_DIR}/ingestor.db
LOG_LEVEL=${LOG_LEVEL}
RUN_INTERVAL_SECONDS=60

# Collectors — auto-detected; edit to customise
ENABLED_COLLECTORS=journald,file,metrics
FILE_GLOBS=/var/log/app/*.log

# CloudWatch (set CLOUDWATCH_ENABLED=true on AWS nodes)
CLOUDWATCH_ENABLED=false
AWS_REGION=us-west-2
EOF
chmod 600 "${INSTALL_DIR}/.env"
success "Config written to ${INSTALL_DIR}/.env"

# ── Register service ──────────────────────────────────────────────────────────
info "Registering service..."

if [[ "${OS}" == "Linux" ]]; then
    # systemd
    cat > /etc/systemd/system/ingestor.service << EOF
[Unit]
Description=Pipeline-IQ Ingestor Agent
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ingestor
Group=ingestor
WorkingDirectory=${INSTALL_DIR}
EnvironmentFile=${INSTALL_DIR}/.env
ExecStart=${VENV_DIR}/bin/ingestor start
Restart=on-failure
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=ingestor
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=${DATA_DIR} ${INSTALL_DIR}

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --quiet ingestor
    systemctl restart ingestor
    success "systemd service enabled and started"

elif [[ "${OS}" == "Darwin" ]]; then
    # launchd
    PLIST=/Library/LaunchDaemons/com.pipeline-iq.ingestor.plist
    mkdir -p /var/log/ingestor
    cat > "${PLIST}" << EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
    "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.pipeline-iq.ingestor</string>

    <key>ProgramArguments</key>
    <array>
        <string>${VENV_DIR}/bin/ingestor</string>
        <string>start</string>
    </array>

    <key>WorkingDirectory</key>
    <string>${INSTALL_DIR}</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>DOTENV_PATH</key><string>${INSTALL_DIR}/.env</string>
        <key>PATH</key><string>${VENV_DIR}/bin:/usr/local/bin:/usr/bin:/bin</string>
        <key>PYTHONUNBUFFERED</key><string>1</string>
    </dict>

    <key>StandardOutPath</key>
    <string>/var/log/ingestor/ingestor.out.log</string>
    <key>StandardErrorPath</key>
    <string>/var/log/ingestor/ingestor.err.log</string>

    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key>
    <dict>
        <key>SuccessfulExit</key><false/>
        <key>Crashed</key><true/>
    </dict>
    <key>ThrottleInterval</key><integer>10</integer>
    <key>UserName</key><string>root</string>
</dict>
</plist>
EOF
    chmod 644 "${PLIST}"
    launchctl unload "${PLIST}" 2>/dev/null || true
    launchctl load -w "${PLIST}"
    success "launchd daemon loaded: com.pipeline-iq.ingestor"
fi

# ── Health check ──────────────────────────────────────────────────────────────
info "Waiting for health endpoint..."
for i in {1..15}; do
    if curl -sf "http://localhost:${HTTP_PORT}/health" >/dev/null 2>&1; then
        success "Health check passed"
        break
    fi
    sleep 2
    if [[ $i -eq 15 ]]; then
        warn "Health check timed out — check logs below"
        if [[ "${OS}" == "Linux" ]]; then
            journalctl -u ingestor --no-pager -n 20
        else
            tail -20 /var/log/ingestor/ingestor.err.log 2>/dev/null || true
        fi
    fi
done

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "${GREEN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║   ✅  Ingestor Agent installed successfully  ║${NC}"
echo -e "${GREEN}╚══════════════════════════════════════════════╝${NC}"
echo ""
echo -e "  Registry : ${CYAN}${REGISTRY_URL}${NC}"
echo -e "  Agent ID : ${CYAN}${AGENT_ID}${NC}"
echo -e "  Install  : ${CYAN}${INSTALL_DIR}${NC}"
echo ""
if [[ "${OS}" == "Linux" ]]; then
echo -e "  Status   : ${CYAN}systemctl status ingestor${NC}"
echo -e "  Logs     : ${CYAN}journalctl -u ingestor -f${NC}"
elif [[ "${OS}" == "Darwin" ]]; then
echo -e "  Status   : ${CYAN}launchctl list com.pipeline-iq.ingestor${NC}"
echo -e "  Logs     : ${CYAN}tail -f /var/log/ingestor/ingestor.out.log${NC}"
fi
echo -e "  Health   : ${CYAN}curl http://localhost:${HTTP_PORT}/health${NC}"
echo -e "  Test run : ${CYAN}${VENV_DIR}/bin/ingestor run-once${NC}"
echo ""
