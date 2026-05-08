# Ansible — Ingestor Agent Provisioning

Cross-platform deployment for the Pipeline-IQ Ingestor Agent.

| Platform | Service manager | Bootstrap script |
|----------|----------------|-----------------|
| Linux (RHEL/Debian/Amazon) | **systemd** | `bootstrap.sh` |
| macOS (12+) | **launchd** (LaunchDaemon) | `bootstrap-macos.sh` |
| Windows (10 / Server 2019+) | **NSSM** (Windows service) | `bootstrap-windows.ps1` |

---

## Quick Start

### Linux (EC2 / bare metal)

```bash
# Self-bootstrap on the node (fetches secrets from AWS SSM):
bash bootstrap.sh

# Or from a control node:
ansible-playbook playbooks/ingestor.yml \
  -i "app-node-1," \
  -e registry_url=http://registry.internal:8200 \
  -e mcp_api_key=secret \
  --become
```

### macOS

```bash
# Self-bootstrap (requires Homebrew + sudo):
bash bootstrap-macos.sh --registry https://registry.yourfacility.com

# Dry-run (discover only, no install):
bash bootstrap-macos.sh --dry-run

# From a control node:
ansible-playbook playbooks/ingestor.yml \
  -i inventory/macos.yml \
  -e registry_url=http://registry.internal:8200
```

**Manage the service:**
```bash
launchctl list com.pipeline-iq.ingestor
launchctl kickstart -k system/com.pipeline-iq.ingestor   # restart
launchctl unload  /Library/LaunchDaemons/com.pipeline-iq.ingestor.plist
tail -f /var/log/ingestor/ingestor.out.log
```

### Windows (run as Administrator)

```powershell
# Self-bootstrap (auto-installs Chocolatey, Python, NSSM):
.\bootstrap-windows.ps1 -RegistryUrl "https://registry.yourfacility.com"

# Dry-run:
.\bootstrap-windows.ps1 -DryRun

# Skip Python install if already present:
.\bootstrap-windows.ps1 -SkipPython
```

**Manage the service:**
```powershell
Get-Service -Name PipelineIQIngestor
Restart-Service PipelineIQIngestor
Get-Content C:\PipelineIQ\ingestor-agent\logs\ingestor-stdout.log -Wait
Invoke-RestMethod http://localhost:8300/health
```

---

## Role: `ingestor`

The main role. Detects the OS at runtime and delegates to:

| Task file | Platform |
|-----------|---------|
| `tasks/linux.yml` | Linux — systemd unit + dedicated service user |
| `tasks/macos.yml` | macOS — launchd LaunchDaemon in `/Library/LaunchDaemons/` |
| `tasks/windows.yml` | Windows — NSSM service via Chocolatey |

### Templates

| Template | Purpose |
|----------|---------|
| `ingestor.service.j2` | systemd unit (Linux) |
| `com.pipeline-iq.ingestor.plist.j2` | launchd plist (macOS) |
| `install-service.ps1.j2` | NSSM install script (Windows) |
| `ingestor.env.j2` | `.env` file (all platforms) |

---

## Role: `ingestor-discover`

Auto-detects what's running on the node (render manager, license server, NFS mounts, log sources, AWS).
Sets Ansible facts used by the `ingestor` role to configure collectors.
**Linux/macOS only** — skipped on Windows.

---

## Variables

See `roles/ingestor/defaults/main.yml` for full defaults.

### Common

| Variable | Default | Description |
|---|---|---|
| `agent_id` | `inventory_hostname` | Unique agent ID |
| `registry_url` | `http://localhost:8200` | Pipeline-IQ registry URL |
| `registry_api_key` | `""` | Registry API key |
| `mcp_api_key` | `""` | MCP server API key |
| `summarizer_backend` | `ollama` | `ollama`, `claude`, or `none` |
| `ingestor_http_port` | `8300` | HTTP API port |
| `enabled_collectors` | `journald,file,metrics` | Comma-separated collectors |
| `run_interval_seconds` | `60` | Cycle interval |
| `log_level` | `info` | Logging level |

### Linux

| Variable | Default |
|---|---|
| `service_user` | `ingestor` |
| `install_dir` | `/opt/ingestor-agent` |
| `data_dir` | `/var/lib/ingestor` |
| `venv_dir` | `/opt/ingestor-agent/venv` |

### macOS

| Variable | Default |
|---|---|
| `macos_install_dir` | `/opt/ingestor-agent` |
| `macos_data_dir` | `/var/lib/ingestor` |
| `macos_venv_dir` | `/opt/ingestor-agent/venv` |
| `macos_log_dir` | `/var/log/ingestor` |

### Windows

| Variable | Default |
|---|---|
| `win_service_name` | `PipelineIQIngestor` |
| `win_install_dir` | `C:\PipelineIQ\ingestor-agent` |
| `win_venv_dir` | `C:\PipelineIQ\ingestor-agent\venv` |
| `win_data_dir` | `C:\PipelineIQ\ingestor-agent\data` |
| `win_log_dir` | `C:\PipelineIQ\ingestor-agent\logs` |
| `win_install_python` | `true` |

---

## Bootstrap from SSM (Linux)

`bootstrap.sh` fetches from AWS SSM:

| Parameter | Variable |
|---|---|
| `/pipeline-iq/registry-url` | `registry_url` |
| `/pipeline-iq/mcp-api-key` | `mcp_api_key` |
| `/pipeline-iq/anthropic-api-key` | `anthropic_api_key` |
| `/pipeline-iq/registry-api-key` | `registry_api_key` |

The instance IAM role must allow `ssm:GetParameter` on these paths.

---

## Sample Inventory — Mixed Fleet

```yaml
# inventory/hosts.yml
all:
  children:

    linux_nodes:
      hosts:
        render-node-01:
          ansible_host: 10.0.1.10
          ansible_user: ec2-user
          ansible_become: true
        render-node-02:
          ansible_host: 10.0.1.11
          ansible_user: ec2-user
          ansible_become: true

    macos_nodes:
      hosts:
        mac-workstation-01:
          ansible_host: 10.0.2.10
          ansible_user: admin
          ansible_python_interpreter: /usr/bin/python3

    windows_nodes:
      hosts:
        win-render-01:
          ansible_host: 10.0.3.10
          ansible_user: Administrator
          ansible_password: "{{ vault_win_password }}"
          ansible_connection: winrm
          ansible_winrm_transport: ntlm
          ansible_winrm_server_cert_validation: ignore
          ansible_port: 5985
```

Deploy to all:

```bash
ansible-playbook playbooks/ingestor.yml \
  -i inventory/hosts.yml \
  -e registry_url=http://registry.internal:8200 \
  -e mcp_api_key=YOUR_KEY
```

---

*Part of the [Pipeline-IQ AIOps platform](../../pipeline-iq/ARCHITECTURE.md).*
