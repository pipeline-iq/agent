#!/bin/bash
# bootstrap.sh — Self-provisioning bootstrap for ingestor-agent nodes
#
# Usage:
#   bash bootstrap.sh                           # fully automated (SSM secrets)
#   bash bootstrap.sh --site my-facility        # named site (saved to state)
#   bash bootstrap.sh --registry https://...    # override registry URL
#   bash bootstrap.sh --dry-run                 # discover only, no deploy
#   bash bootstrap.sh --execution-mode manual   # don't auto-execute playbooks

set -euo pipefail

# ── Parse arguments ────────────────────────────────────────────────────────────
SITE_NAME=""
REGISTRY_URL=""
EXECUTION_MODE="auto"
DRY_RUN=false
AWS_REGION="${AWS_REGION:-us-west-2}"
SSM_PREFIX="${SSM_PREFIX:-/pipeline-iq}"

while [[ $# -gt 0 ]]; do
    case $1 in
        --site)           SITE_NAME="$2";       shift 2 ;;
        --registry)       REGISTRY_URL="$2";    shift 2 ;;
        --execution-mode) EXECUTION_MODE="$2";  shift 2 ;;
        --dry-run)        DRY_RUN=true;         shift ;;
        --region)         AWS_REGION="$2";      shift 2 ;;
        *) echo "Unknown arg: $1"; shift ;;
    esac
done

ANSIBLE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_FILE="${ANSIBLE_DIR}/.site-state.json"

exec > >(tee -a /var/log/pipeline-iq-ingestor-bootstrap.log) 2>&1
echo "═══════════════════════════════════════════════════"
echo "  Pipeline-IQ Ingestor Bootstrap"
echo "  Site: ${SITE_NAME:-auto-detect}"
echo "  Time: $(date)"
echo "═══════════════════════════════════════════════════"

# ── Install Ansible ────────────────────────────────────────────────────────────
if ! command -v ansible-playbook &>/dev/null; then
    echo "--- Installing Ansible..."
    dnf install -y ansible-core python3-pip git 2>/dev/null || \
    yum install -y ansible python3-pip git
fi

ansible-galaxy collection install amazon.aws community.general --ignore-errors 2>/dev/null || true

# ── Fetch secrets from SSM ─────────────────────────────────────────────────────
echo "--- Fetching configuration..."
SECRETS_FILE="${ANSIBLE_DIR}/vault/.ssm-secrets.yml"
mkdir -p "${ANSIBLE_DIR}/vault"
cat > "${SECRETS_FILE}" << 'EOF'
# Auto-generated — do not commit
EOF
chmod 600 "${SECRETS_FILE}"

fetch_ssm() {
    local name="$1" key="$2"
    local value
    value=$(aws ssm get-parameter --name "${SSM_PREFIX}/${name}" \
        --with-decryption --region "${AWS_REGION}" \
        --query Parameter.Value --output text 2>/dev/null || echo "")
    if [[ -n "${value}" ]]; then
        echo "${key}: \"${value}\"" >> "${SECRETS_FILE}"
        return 0
    fi
    return 1
}

fetch_ssm "mcp-api-key"       "mcp_api_key"      || true
fetch_ssm "anthropic-api-key" "anthropic_api_key" || true
fetch_ssm "token-flow-jwt"    "token_flow_jwt"    || true

# Registry URL — SSM first, then arg, then prompt
if [[ -z "${REGISTRY_URL}" ]]; then
    REGISTRY_URL=$(aws ssm get-parameter --name "${SSM_PREFIX}/registry-url" \
        --with-decryption --region "${AWS_REGION}" \
        --query Parameter.Value --output text 2>/dev/null || echo "")
fi

if [[ -z "${REGISTRY_URL}" ]]; then
    echo ""
    read -rp "  Pipeline-IQ Registry URL (e.g. https://registry.yourfacility.com): " REGISTRY_URL
fi

echo "registry_url: \"${REGISTRY_URL}\"" >> "${SECRETS_FILE}"
echo "execution_mode: \"${EXECUTION_MODE}\"" >> "${SECRETS_FILE}"
[[ -n "${SITE_NAME}" ]] && echo "agent_id: \"ingestor-${SITE_NAME}-$(hostname -s)\"" >> "${SECRETS_FILE}"

# ── Run discovery first ─────────────────────────────────────────────────────────
echo ""
echo "--- Running site auto-discovery..."

# Write local inventory
cat > /tmp/ingestor-inventory.yml << EOF
all:
  hosts:
    localhost:
      ansible_connection: local
      ansible_python_interpreter: /usr/bin/python3
EOF

cd "${ANSIBLE_DIR}"

# Discovery run (always runs, even in dry-run mode)
ansible-playbook playbooks/ingestor.yml \
    -i /tmp/ingestor-inventory.yml \
    --connection=local \
    --extra-vars "@vault/.ssm-secrets.yml" \
    --tags discover \
    -v 2>&1 | grep -E "(TASK|ok:|changed:|DISCOVERY|═══|────|manager|License|Journal|Syslog|AWS|collector)"

if [[ "${DRY_RUN}" == "true" ]]; then
    echo ""
    echo "✅ Dry-run complete — discovery only. Re-run without --dry-run to deploy."
    exit 0
fi

# ── Deploy ─────────────────────────────────────────────────────────────────────
echo ""
echo "--- Deploying ingestor agent..."

ansible-playbook playbooks/ingestor.yml \
    -i /tmp/ingestor-inventory.yml \
    --connection=local \
    --extra-vars "@vault/.ssm-secrets.yml" \
    --tags deploy \
    -v

# ── Save site state ─────────────────────────────────────────────────────────────
cat > "${STATE_FILE}" << EOF
{
  "site_name": "${SITE_NAME}",
  "registry_url": "${REGISTRY_URL}",
  "execution_mode": "${EXECUTION_MODE}",
  "bootstrapped_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "hostname": "$(hostname -f)"
}
EOF

echo ""
echo "═══════════════════════════════════════════════════"
echo "  ✅ Ingestor bootstrap complete"
echo "  Site:     ${SITE_NAME:-$(hostname -s)}"
echo "  Registry: ${REGISTRY_URL}"
echo "  Mode:     ${EXECUTION_MODE}"
echo ""
echo "  Check status:  ingestor status"
echo "  Test run:      ingestor run-once"
echo "  Dry dispatch:  ingestor test-dispatch"
echo "═══════════════════════════════════════════════════"
