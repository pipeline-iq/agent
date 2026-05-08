#!/bin/bash
# bootstrap-macos.sh — Self-provisioning bootstrap for macOS ingestor nodes
#
# Installs ingestor-agent as a LaunchDaemon via Ansible.
#
# Usage:
#   bash bootstrap-macos.sh
#   bash bootstrap-macos.sh --registry https://registry.yourfacility.com
#   bash bootstrap-macos.sh --dry-run
#
# Requirements:
#   - macOS 12+ (Monterey or later recommended)
#   - Homebrew installed (https://brew.sh)
#   - sudo access

set -euo pipefail

ANSIBLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_FILE="${ANSIBLE_DIR}/.site-state.json"

REGISTRY_URL=""
DRY_RUN=false
SITE_NAME=""

while [[ $# -gt 0 ]]; do
    case $1 in
        --registry) REGISTRY_URL="$2"; shift 2 ;;
        --site)     SITE_NAME="$2";    shift 2 ;;
        --dry-run)  DRY_RUN=true;      shift ;;
        *) echo "Unknown arg: $1"; shift ;;
    esac
done

LOG_FILE="/var/log/pipeline-iq-ingestor-bootstrap.log"
sudo touch "${LOG_FILE}" && sudo chmod 644 "${LOG_FILE}"
exec > >(tee -a "${LOG_FILE}") 2>&1

echo "═══════════════════════════════════════════════════"
echo "  Pipeline-IQ Ingestor Bootstrap (macOS / launchd)"
echo "  Host: $(hostname -s)"
echo "  Time: $(date)"
echo "═══════════════════════════════════════════════════"

# ── Homebrew check ─────────────────────────────────────────────────────────────
if ! command -v brew &>/dev/null; then
    echo "❌  Homebrew not found. Install from https://brew.sh then re-run."
    exit 1
fi

# ── Install Ansible via pip ────────────────────────────────────────────────────
if ! command -v ansible-playbook &>/dev/null; then
    echo "--- Installing Ansible via pip..."
    pip3 install --quiet ansible
fi
ansible-galaxy collection install community.general --ignore-errors 2>/dev/null || true

# ── Registry URL ──────────────────────────────────────────────────────────────
if [[ -z "${REGISTRY_URL}" && -f "${STATE_FILE}" ]]; then
    REGISTRY_URL=$(python3 -c "import json,sys; d=json.load(open('${STATE_FILE}')); print(d.get('registry_url',''))")
fi

if [[ -z "${REGISTRY_URL}" ]]; then
    echo ""
    read -rp "  Pipeline-IQ Registry URL (e.g. https://registry.yourfacility.com): " REGISTRY_URL
fi

# ── Extra vars file ────────────────────────────────────────────────────────────
VARS_FILE="$(mktemp /tmp/ingestor-vars.XXXXXX.yml)"
trap 'rm -f "${VARS_FILE}"' EXIT
cat > "${VARS_FILE}" << EOF
registry_url: "${REGISTRY_URL}"
agent_id: "ingestor-${SITE_NAME:-$(hostname -s)}"
EOF

# ── Local inventory ────────────────────────────────────────────────────────────
cat > /tmp/ingestor-inventory.yml << 'EOF'
all:
  hosts:
    localhost:
      ansible_connection: local
      ansible_python_interpreter: /usr/bin/python3
EOF

cd "${ANSIBLE_DIR}"

if [[ "${DRY_RUN}" == "true" ]]; then
    echo "--- Dry-run mode: discovery only"
    ansible-playbook playbooks/ingestor.yml \
        -i /tmp/ingestor-inventory.yml \
        --connection=local \
        --extra-vars "@${VARS_FILE}" \
        --tags discover \
        -v 2>&1 | grep -E "(TASK|ok:|changed:|DISCOVERY|═══|────|manager|License|Journal|Syslog|AWS|collector)"
    echo "✅ Dry-run complete. Re-run without --dry-run to deploy."
    exit 0
fi

echo "--- Deploying ingestor agent (macOS / launchd)..."
sudo ansible-playbook playbooks/ingestor.yml \
    -i /tmp/ingestor-inventory.yml \
    --connection=local \
    --extra-vars "@${VARS_FILE}" \
    --tags deploy \
    -v

# ── Save state ─────────────────────────────────────────────────────────────────
cat > "${STATE_FILE}" << EOF
{
  "platform": "macos",
  "site_name": "${SITE_NAME:-$(hostname -s)}",
  "registry_url": "${REGISTRY_URL}",
  "bootstrapped_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "hostname": "$(hostname -f)"
}
EOF

echo ""
echo "═══════════════════════════════════════════════════"
echo "  ✅ Ingestor bootstrap complete (macOS)"
echo ""
echo "  Registry: ${REGISTRY_URL}"
echo "  Service:  com.pipeline-iq.ingestor"
echo ""
echo "  Status:   launchctl list com.pipeline-iq.ingestor"
echo "  Logs:     tail -f /var/log/ingestor/ingestor.out.log"
echo "  Health:   curl http://localhost:8300/health"
echo "═══════════════════════════════════════════════════"
