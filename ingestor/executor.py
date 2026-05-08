"""
ingestor.executor — Local Ansible playbook executor.

Receives playbook_yaml from MCP dispatch results and executes
ansible-playbook --connection=local on this node.

Execution modes:
  auto    — execute immediately if auto_executable=True
  manual  — log playbook, skip execution, alert operator
  dry_run — run with --check flag (no changes made)
  off     — never execute (log only)
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class ExecutionResult:
    """Result of a local playbook execution."""

    playbook_id: str
    tool: str
    capability: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    dry_run: bool
    executed: bool
    skipped_reason: Optional[str] = None

    @property
    def success(self) -> bool:
        """True if the playbook executed and exited cleanly."""
        return self.exit_code == 0 and self.executed


# Playbook types considered safe for auto-execution.
# Must match template names used in mcp-render / mcp-storage / mcp-licensing.
AUTO_SAFE_PLAYBOOK_HINTS: set[str] = {
    "restart_worker",
    "requeue_frames",
    "repair_nfs_mount",
    "restart_rlm",
    "restart_flexnet",
    "recycle_checkouts",
    "set_io_limits",
}


class PlaybookExecutor:
    """Execute Ansible playbooks returned by MCP tools locally.

    Respects *execution_mode*:

    - ``auto``    — execute if ``auto_executable=True`` AND hint is in safe list.
    - ``manual``  — always skip; save playbook for operator review.
    - ``dry_run`` — execute with ``--check`` (no changes applied).
    - ``off``     — never execute; log only.

    All playbooks are saved to *pending_dir* regardless of execution mode so
    operators can always review what was received.
    """

    def __init__(
        self,
        execution_mode: str = "auto",
        ansible_bin: str = "ansible-playbook",
        pending_dir: str = "/var/lib/ingestor/pending-playbooks",
        db_conn=None,
    ) -> None:
        """Create a PlaybookExecutor.

        Args:
            execution_mode: One of ``auto``, ``manual``, ``dry_run``, ``off``.
            ansible_bin:    Path or name of the ``ansible-playbook`` binary.
            pending_dir:    Directory where playbooks are persisted before/after execution.
            db_conn:        Optional open ``sqlite3.Connection`` for result logging.
        """
        self.execution_mode = execution_mode.lower()
        self.ansible_bin = ansible_bin
        self.pending_dir = Path(pending_dir)
        self.pending_dir.mkdir(parents=True, exist_ok=True)
        self._db_conn = db_conn

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def _is_auto_safe(self, playbook_hint: str, auto_executable: bool) -> bool:
        """Return True if this playbook may be auto-executed."""
        if not auto_executable:
            return False
        return playbook_hint in AUTO_SAFE_PLAYBOOK_HINTS

    async def execute(
        self,
        playbook_yaml: str,
        tool: str,
        capability: str,
        playbook_hint: str = "unknown",
        auto_executable: bool = False,
        extra_vars: Optional[dict] = None,
    ) -> ExecutionResult:
        """Execute or queue a playbook based on ``execution_mode``.

        Args:
            playbook_yaml:   Complete Ansible playbook YAML string.
            tool:            MCP tool name that generated this playbook.
            capability:      MCP capability string.
            playbook_hint:   Template name hint (e.g. ``"restart_worker"``).
            auto_executable: Whether the MCP flagged this as safe to auto-run.
            extra_vars:      Extra variables to pass to ``ansible-playbook``.

        Returns:
            :class:`ExecutionResult` — never raises.
        """
        playbook_id = f"{tool}-{int(time.time())}"
        start_ms = time.time()

        # Always save to pending dir so operators can audit
        pending_path = self.pending_dir / f"{playbook_id}.yml"
        try:
            pending_path.write_text(playbook_yaml)
            logger.info(
                "Playbook saved: %s (hint=%s, auto_executable=%s)",
                pending_path, playbook_hint, auto_executable,
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to save playbook to pending dir: %s", exc)

        # Determine whether to execute
        should_execute = False
        dry_run = False
        skip_reason: Optional[str] = None

        if self.execution_mode == "off":
            skip_reason = "execution_mode=off"
        elif self.execution_mode == "manual":
            skip_reason = f"execution_mode=manual — playbook saved to {pending_path}"
        elif self.execution_mode == "dry_run":
            should_execute = True
            dry_run = True
        elif self.execution_mode == "auto":
            if self._is_auto_safe(playbook_hint, auto_executable):
                should_execute = True
            else:
                skip_reason = (
                    f"not auto-safe (hint={playbook_hint}, auto_executable={auto_executable}) "
                    f"— saved to {pending_path} for manual review"
                )
        else:
            skip_reason = f"unknown execution_mode={self.execution_mode!r}"

        if not should_execute:
            logger.info("Skipping execution: %s", skip_reason)
            duration_ms = int((time.time() - start_ms) * 1000)
            result = ExecutionResult(
                playbook_id=playbook_id,
                tool=tool,
                capability=capability,
                exit_code=0,
                stdout="",
                stderr="",
                duration_ms=duration_ms,
                dry_run=False,
                executed=False,
                skipped_reason=skip_reason,
            )
            self._log_result(result)
            return result

        return await self._run_ansible(
            playbook_path=str(pending_path),
            playbook_id=playbook_id,
            tool=tool,
            capability=capability,
            dry_run=dry_run,
            extra_vars=extra_vars or {},
            start_ms=start_ms,
        )

    async def list_pending(self) -> list[dict]:
        """Return playbooks saved but not yet successfully executed.

        Returns:
            List of dicts with ``playbook_id``, ``path``, ``size_bytes``, ``created_at``.
        """
        pending = []
        for f in sorted(self.pending_dir.glob("*.yml")):
            try:
                pending.append({
                    "playbook_id": f.stem,
                    "path": str(f),
                    "size_bytes": f.stat().st_size,
                    "created_at": datetime.fromtimestamp(
                        f.stat().st_ctime, tz=timezone.utc
                    ).isoformat(),
                })
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not stat pending playbook %s: %s", f, exc)
        return pending

    async def execute_pending(self, playbook_id: str) -> ExecutionResult:
        """Manually approve and execute a pending playbook by ID.

        Args:
            playbook_id: Stem of the ``.yml`` file in *pending_dir*.

        Returns:
            :class:`ExecutionResult`.

        Raises:
            FileNotFoundError: If the playbook is not found in *pending_dir*.
        """
        path = self.pending_dir / f"{playbook_id}.yml"
        if not path.exists():
            raise FileNotFoundError(f"Pending playbook not found: {playbook_id}")
        playbook_yaml = path.read_text()
        return await self.execute(
            playbook_yaml=playbook_yaml,
            tool="manual",
            capability="manual",
            playbook_hint="manual_approval",
            auto_executable=True,  # operator explicitly approved
        )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    async def _run_ansible(
        self,
        playbook_path: str,
        playbook_id: str,
        tool: str,
        capability: str,
        dry_run: bool,
        extra_vars: dict,
        start_ms: float,
    ) -> ExecutionResult:
        """Run ``ansible-playbook`` as an async subprocess."""
        cmd = [
            self.ansible_bin,
            playbook_path,
            "--connection=local",
            "-v",
        ]
        if dry_run:
            cmd.append("--check")
        if extra_vars:
            cmd.extend(["--extra-vars", json.dumps(extra_vars)])

        logger.info("Running: %s", " ".join(cmd))

        exit_code = -1
        stdout = ""
        stderr = ""

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=300
            )
            exit_code = proc.returncode or 0
            stdout = stdout_bytes.decode(errors="replace")
            stderr = stderr_bytes.decode(errors="replace")
        except asyncio.TimeoutError:
            stderr = "Playbook execution timed out after 300s"
            logger.error("Playbook %s timed out", playbook_id)
        except Exception as exc:  # noqa: BLE001
            stderr = str(exc)
            logger.error("Playbook %s failed to run: %s", playbook_id, exc)

        duration_ms = int((time.time() - start_ms) * 1000)
        status = "✅ success" if exit_code == 0 else "❌ failed"
        logger.info(
            "Playbook %s %s (exit=%d, %dms)", playbook_id, status, exit_code, duration_ms
        )

        result = ExecutionResult(
            playbook_id=playbook_id,
            tool=tool,
            capability=capability,
            exit_code=exit_code,
            stdout=stdout[-5000:],   # cap at ~5 KB
            stderr=stderr[-2000:],
            duration_ms=duration_ms,
            dry_run=dry_run,
            executed=True,
        )
        self._log_result(result)
        return result

    def _log_result(self, result: ExecutionResult) -> None:
        """Persist an :class:`ExecutionResult` to the database (non-fatal)."""
        if self._db_conn is None:
            return
        try:
            self._db_conn.execute(
                """INSERT INTO playbook_executions
                   (playbook_id, tool, capability, exit_code, stdout, stderr,
                    duration_ms, dry_run, executed, skipped_reason, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,datetime('now'))""",
                (
                    result.playbook_id,
                    result.tool,
                    result.capability,
                    result.exit_code,
                    result.stdout,
                    result.stderr,
                    result.duration_ms,
                    int(result.dry_run),
                    int(result.executed),
                    result.skipped_reason,
                ),
            )
            self._db_conn.commit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("Failed to log execution result (non-fatal): %s", exc)
