# Ingestor Agent

## Install

**Linux / macOS** — one command, run as root (Linux) or with sudo (macOS):

```bash
curl -fsSL https://raw.githubusercontent.com/pipeline-iq/agent/main/install.sh | \
  REGISTRY_URL=https://registry.yourfacility.com bash
```

**Windows** — one command, run as Administrator in PowerShell:

```powershell
$env:REGISTRY_URL="https://registry.yourfacility.com"
iwr -useb https://raw.githubusercontent.com/pipeline-iq/agent/main/install.ps1 | iex
```

That's it. The installer:
- Detects your OS (Linux → systemd, macOS → launchd, Windows → NSSM)
- Installs Python 3.11+ if missing (via apt/dnf/Homebrew/Chocolatey)
- `git clone` + `pip install` from source into an isolated virtualenv
- Writes `/opt/pipeline-iq-agent/.env` (or `C:\PipelineIQ\pipeline-iq-agent\.env`)
- Registers and starts the background service automatically
- Health-checks the HTTP API before finishing

**Optional env vars:**
```bash
REGISTRY_URL=...        # required — pipeline-iq registry endpoint
MCP_API_KEY=...         # optional
ANTHROPIC_API_KEY=...   # optional — enables Claude-based summarisation
AGENT_ID=...            # default: hostname
HTTP_PORT=8300          # default: 8300
```

---

The **pipeline-iq-agent** runs on every app node in the pipeline-iq fleet.  It
collects raw data (logs, metrics, events), pre-summarizes them locally, and
routes the compact payloads to the correct MCP server via the pipeline-iq
capabilities registry.

Raw logs are **never** sent.  Every dispatch is a short, structured summary
that fits comfortably within an MCP tool call.

---

## Architecture

```
App node
  │
  ├─ journald (journalctl)
  ├─ syslog  (/var/log/syslog or /var/log/messages)
  ├─ files   (glob patterns — /var/log/app/*.log, etc.)
  ├─ metrics (psutil — CPU, memory, disk, load average)
  └─ cloudwatch (AWS CloudWatch Logs, optional)
         │
         ▼
  ┌─────────────────────────────┐
  │  Collectors                 │  pull raw data per source type
  └─────────────┬───────────────┘
                │  list[CollectedItem]
                ▼
  ┌─────────────────────────────┐
  │  Chunker                    │  groups items into ~4K-token chunks
  └─────────────┬───────────────┘
                │  list[Chunk]
                ▼
  ┌─────────────────────────────┐
  │  Scorer + Classifier        │  score 0-1, classify to routing category
  └─────────────┬───────────────┘
                │
                ▼
  ┌─────────────────────────────┐
  │  Summarizer                 │  extractive (no LLM)
  └─────────────┬───────────────┘
                │  list[SummarizedChunk]
                ▼
  ┌─────────────────────────────┐
  │  Dispatcher                 │  POST to MCP via registry routing
  └─────────────┬───────────────┘
                │  GET /route/{capability}
                ▼
  ┌─────────────────────────────┐
  │  pipeline-iq Registry       │  returns MCP instance address
  └─────────────┬───────────────┘
                │  POST /mcp/message
                ▼
       Correct MCP server
```

---

## How Routing Works

Each chunk is classified into one of four categories:

| Classification | Trigger | Default Capability |
|---|---|---|
| `logs.error` | error/exception/traceback keywords | `ansible.playbook.generate` |
| `logs.warn` | warning/degraded keywords | `log.analysis.summarize` |
| `metrics.alert` | metric threshold breach | `ansible.playbook.generate` |
| `logs.info` | everything else | `log.analysis.summarize` |

The mapping is configurable via the `routing` dict in `AgentConfig` (or the
`ROUTING_*` env vars once you extend the env template).

The dispatcher looks up the MCP endpoint by calling:

```
GET {registry_url}/route/{capability}
→ { instance_id, address, port, capability }
```

Then POSTs the summarized payload to `{address}:{port}/mcp/message`.

---

## Summarization

All summarization is **extractive** — no LLM, no GPU, no external API calls.

The summarizer takes the first + last line per source group, plus all
error/exception lines, truncated to 500 chars.  This is safe to run
alongside GPU-intensive workloads (render farms, ML training) with zero
resource contention.

---

## Cursor-Based Resumption

Every collector tracks its position using an opaque *cursor* string:

| Collector | Cursor type |
|---|---|
| `journald` | Journald `__CURSOR` field |
| `syslog` | Byte offset + inode |
| `file` | JSON dict: `{path: {offset, inode}}` |
| `cloudwatch` | `nextToken` per log group |
| `metrics` | ISO timestamp of last sample |

After every successful cycle, cursors are persisted to SQLite
(`cursor_state` table).  On restart the agent resumes from exactly where it
left off — no duplicates, no gaps.

Log rotation is handled by comparing the current inode against the stored
inode.  If they differ, the offset resets to 0.

---

## Adding a New Collector

1. Create `ingestor/collectors/my_source.py`:

```python
from ingestor.collectors.base import BaseCollector, CollectedItem

class MySourceCollector(BaseCollector):
    name = "my_source"

    async def collect(self, since=None, cursor=None) -> list[CollectedItem]:
        # fetch your data, respect cursor for resumption
        ...

    def get_cursor(self) -> str:
        # return current position as opaque string
        ...

    async def is_available(self) -> bool:
        # return False if the source isn't accessible
        ...
```

2. Import and register it in `ingestor/collectors/__init__.py`.

3. Add its name to `ENABLED_COLLECTORS` in `.env` or Ansible vars.

4. Instantiate it in `IngestorAgent._build_collectors()` in `ingestor/agent.py`.

---

## Routing Config Reference

Default routing in `AgentConfig`:

```python
routing = {
    "logs.error":    "ansible.playbook.generate",
    "logs.warn":     "log.analysis.summarize",
    "metrics.alert": "ansible.playbook.generate",
    "logs.info":     "log.analysis.summarize",
}
```

Keys are classification strings (from `scorer.classify_chunk`).
Values are MCP capability names registered in pipeline-iq.

---

## API Reference

### `GET /health`

```bash
curl http://localhost:8300/health
```

```json
{
  "status": "ok",
  "agent_id": "ingestor-1",
  "node": "ip-172-31-39-104",
  "uptime_seconds": 3600,
  "collectors": {"journald": true, "file": false, "metrics": true},
  "registry_reachable": true,
  "last_run_at": "2026-05-07T19:00:01Z"
}
```

### `GET /status`

```bash
curl http://localhost:8300/status
```

Returns detailed run statistics, per-collector cursor info, and dispatch
counts by capability.

### `POST /ingest/trigger`

Run one full cycle immediately:

```bash
curl -X POST http://localhost:8300/ingest/trigger
```

```json
{
  "items_collected": 42,
  "chunks_created": 3,
  "chunks_dispatched": 3,
  "errors": 0,
  "duration_ms": 1240,
  "run_id": 15
}
```

### `POST /ingest/file`

Ingest a specific file on demand:

```bash
curl -X POST http://localhost:8300/ingest/file \
  -H "Content-Type: application/json" \
  -d '{"path": "/var/log/nginx/error.log", "capability": "log.analysis.summarize"}'
```

---

## Ansible Provisioning

### Prerequisites

- Python 3.11+ on the target
- `ansible-core` on the control node (or run `bootstrap.sh` on the target)

### Deploy to a host

```bash
cd ansible
ansible-playbook playbooks/ingestor.yml \
  -i "app-node-1," \
  -e registry_url=http://registry.internal:8200 \
  -e mcp_api_key=your-api-key \
  --become
```

### Bootstrap on the instance itself (no control node)

```bash
# Requires IAM role with ssm:GetParameter
bash ansible/bootstrap.sh
```

### Key vars

See `ansible/roles/ingestor/defaults/main.yml`.

---

## Daemon Mode vs Cron Mode

### Daemon (default)

```bash
ingestor start
```

Runs continuously, polling every `RUN_INTERVAL_SECONDS` (default: 60s).
Managed by systemd in production.

### Cron mode

```bash
# Run once and exit — ideal for cron or ECS scheduled tasks
ingestor run-once
```

Example crontab entry (every 5 minutes):

```
*/5 * * * * /opt/pipeline-iq-agent/venv/bin/ingestor run-once >> /var/log/ingestor-cron.log 2>&1
```

---

## CloudWatch Setup

### Enable the collector

```bash
CLOUDWATCH_ENABLED=true
CLOUDWATCH_LOG_GROUPS=/aws/lambda/my-function,/ecs/my-service
AWS_REGION=us-west-2
```

### Required IAM permissions

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "logs:DescribeLogStreams",
        "logs:GetLogEvents",
        "logs:FilterLogEvents"
      ],
      "Resource": "arn:aws:logs:us-west-2:*:log-group:*"
    }
  ]
}
```

The CloudWatch collector fails gracefully if boto3 is not installed, if the
IAM role lacks permissions, or if the network is unreachable.

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `AGENT_ID` | `ingestor-1` | Unique identifier for this agent |
| `REGISTRY_URL` | `http://localhost:8200` | pipeline-iq registry |
| `REGISTRY_API_KEY` | — | Registry API key |
| `MCP_API_KEY` | — | MCP server API key |

| `ENABLED_COLLECTORS` | `journald,file,metrics` | Comma-separated |
| `FILE_GLOBS` | `/var/log/app/*.log` | Semicolon-separated globs |
| `RUN_INTERVAL_SECONDS` | `60` | Cycle interval |
| `HTTP_PORT` | `8300` | FastAPI listen port |
| `DB_PATH` | `~/.openclaw/data/ingestor.db` | SQLite path |
| `CLOUDWATCH_ENABLED` | `false` | Enable CloudWatch collector |
| `CLOUDWATCH_LOG_GROUPS` | — | Comma-separated log group names |
| `AWS_REGION` | `us-west-2` | AWS region for CloudWatch |
| `LOG_LEVEL` | `info` | Logging level |

---

## Development

```bash
# Create virtualenv
python3 -m venv .venv
source .venv/bin/activate

# Core install (metrics, file, journald, syslog collectors)
pip install -r requirements.txt
pip install -e .

# With CloudWatch support
pip install -r requirements-cloudwatch.txt
pip install -e ".[cloudwatch]"

# Full dev install
pip install -r requirements-dev.txt
pip install -e ".[dev]"

# Copy example env
cp .env.example .env
# Edit .env with your settings

# Run one cycle
ingestor run-once

# Start daemon
ingestor start

# Debug: stream items without dispatching
ingestor tail

# Preview dispatch payload without sending
ingestor test-dispatch
```

---

*Part of the Pipeline-IQ AIOps platform. See [full architecture](../pipeline-iq/ARCHITECTURE.md).*
