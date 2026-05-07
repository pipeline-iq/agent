# Ansible — Ingestor Agent Provisioning

## Quick Start

```bash
# On a fresh EC2 instance with an IAM role that has SSM read access:
curl -fsSL https://raw.githubusercontent.com/.../bootstrap.sh | bash
```

Or from a control node:

```bash
cd ansible
ansible-playbook playbooks/ingestor.yml \
  -i inventory/hosts.ini \
  -e registry_url=http://your-registry:8200 \
  -e mcp_api_key=secret \
  --become
```

## Variables

See `roles/ingestor/defaults/main.yml` for full defaults.

Key variables:

| Variable | Default | Description |
|---|---|---|
| `agent_id` | `inventory_hostname` | Unique agent identifier |
| `registry_url` | `http://localhost:8200` | Pipeline-IQ registry URL |
| `registry_api_key` | `""` | Registry API key |
| `mcp_api_key` | `""` | MCP server API key |
| `summarizer_backend` | `ollama` | `ollama`, `claude`, or `none` |
| `ingestor_http_port` | `8300` | HTTP API port |
| `service_user` | `ingestor` | System user to run the service |
| `enabled_collectors` | `journald,file,metrics` | Comma-separated collector names |

## Bootstrap from SSM

`bootstrap.sh` fetches the following SSM parameters:

- `/pipeline-iq/registry-url` — registry endpoint
- `/pipeline-iq/mcp-api-key` — MCP API key
- `/pipeline-iq/anthropic-api-key` — Claude API key (optional)
- `/pipeline-iq/registry-api-key` — registry API key (optional)

The instance IAM role must allow `ssm:GetParameter` on these paths.
