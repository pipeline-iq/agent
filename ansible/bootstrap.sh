#!/usr/bin/env bash
# bootstrap.sh — Bootstrap the ingestor-agent on an EC2 instance.
# Usage: bash bootstrap.sh
#
# Requires:
#   - AWS CLI configured (instance role or credentials)
#   - SSM parameters:
#       /pipeline-iq/registry-url
#       /pipeline-iq/mcp-api-key
#       /pipeline-iq/anthropic-api-key  (optional)
#       /pipeline-iq/registry-api-key   (optional)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
AWS_REGION="${AWS_REGION:-us-west-2}"

log() { echo "[bootstrap] $*"; }
die() { echo "[bootstrap] ERROR: $*" >&2; exit 1; }

# ---------------------------------------------------------------------------
# 1. Install ansible-core
# ---------------------------------------------------------------------------
log "Installing ansible-core…"
if command -v dnf &>/dev/null; then
    dnf install -y python3 python3-pip rsync
elif command -v apt-get &>/dev/null; then
    apt-get update -q
    apt-get install -y python3 python3-pip rsync
fi

pip3 install --quiet ansible-core

# ---------------------------------------------------------------------------
# 2. Fetch secrets from AWS SSM
# ---------------------------------------------------------------------------
log "Fetching secrets from SSM (region: ${AWS_REGION})…"

ssm_get() {
    local param="$1"
    aws ssm get-parameter \
        --name "${param}" \
        --with-decryption \
        --region "${AWS_REGION}" \
        --query "Parameter.Value" \
        --output text 2>/dev/null || echo ""
}

REGISTRY_URL="$(ssm_get /pipeline-iq/registry-url)"
MCP_API_KEY="$(ssm_get /pipeline-iq/mcp-api-key)"
ANTHROPIC_API_KEY="$(ssm_get /pipeline-iq/anthropic-api-key)"
REGISTRY_API_KEY="$(ssm_get /pipeline-iq/registry-api-key)"

[[ -z "${REGISTRY_URL}" ]] && die "Could not fetch /pipeline-iq/registry-url from SSM"

log "Registry URL: ${REGISTRY_URL}"

# ---------------------------------------------------------------------------
# 3. Run Ansible playbook locally
# ---------------------------------------------------------------------------
log "Running Ansible playbook…"

cd "${SCRIPT_DIR}"

ANSIBLE_STDOUT_CALLBACK=yaml \
ansible-playbook playbooks/ingestor.yml \
    --connection=local \
    --inventory=localhost, \
    -e "target=localhost" \
    -e "install_common=false" \
    -e "registry_url=${REGISTRY_URL}" \
    -e "mcp_api_key=${MCP_API_KEY}" \
    -e "anthropic_api_key=${ANTHROPIC_API_KEY}" \
    -e "registry_api_key=${REGISTRY_API_KEY}" \
    "$@"

log "Bootstrap complete! Ingestor agent is running."
log "Check status: curl http://localhost:8300/health"
