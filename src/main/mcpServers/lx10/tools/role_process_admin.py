"""
Role-based process administration tool for MCP server.

This module manages fixed process groups on logical servers by executing commands
over SSH using username/password authentication only.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import shlex
import time
from typing import Any, Dict, List, Optional

import paramiko
from .board_access import connect_ssh
from .runtime_settings import port_setting

MAX_STREAM_CHARS = 2000
DEFAULT_VERSION_FILE = "/opt/soft/Version/runVer.cfg"
DEFAULT_VERSION_KEY = "currVer"


def _env_or_default(server_id: str, field: str, default: str) -> str:
    env_key = f"ROLE_PROCESS_ADMIN_{server_id.upper()}_{field.upper()}"
    return os.environ.get(env_key, default)


@dataclasses.dataclass
class SSHConnectionInfo:
    hostname: str
    username: str
    password: str
    port: int = 22
    timeout: int = 10


@dataclasses.dataclass
class ProcessConfig:
    name: str
    relative_binary: str
    cpu_core: str
    log_path: str
    version_file: Optional[str] = None
    version_key: Optional[str] = None


@dataclasses.dataclass
class ServerProcessGroup:
    ssh: SSHConnectionInfo
    processes: List[ProcessConfig]
    version_file: str = DEFAULT_VERSION_FILE
    version_key: str = DEFAULT_VERSION_KEY


def _build_default_config() -> Dict[str, ServerProcessGroup]:
    """Create default configuration with environment overrides."""

    default_hosts = {
        "cucp": "127.0.0.1",
        "cuup": "172.77.245.112",
        "du": "172.77.245.113",
        "dvb": "172.77.245.118",
    }

    def mk_server(server_id: str, processes: List[ProcessConfig]) -> ServerProcessGroup:
        default_host = default_hosts[server_id]
        if server_id == "cucp":
            default_host = os.environ.get("RAVEN_LX10_SSH_HOST") or os.environ.get("RAVEN_LX10_DEVICE_IP", "")
        else:
            default_host = os.environ.get(f"RAVEN_LX10_{server_id.upper()}_IP") or (
                default_host if os.environ.get("RAVEN_LX10_DEVICE_IP") else ""
            )
        return ServerProcessGroup(
            ssh=SSHConnectionInfo(
                hostname=_env_or_default(server_id, "host", default_host),
                port=int(_env_or_default(server_id, "port", str(port_setting("RAVEN_LX10_SSH_PORT", 22)))),
                username=_env_or_default(server_id, "user", os.environ.get("RAVEN_LX10_SSH_USERNAME", "root")),
                password=_env_or_default(server_id, "password", os.environ.get("RAVEN_LX10_SSH_PASSWORD", "")),
            ),
            processes=processes,
        )

    return {
        "cucp": mk_server(
            "cucp",
            processes=[
                ProcessConfig(
                    name="gnb-oam-lx10",
                    relative_binary="gnb/gnb-oam-lx10",
                    cpu_core="0",
                    log_path="/tmp/oam/log/gnb-oam-lx10-console.log",
                )
            ],
        ),
        "cuup": mk_server(
            "cuup",
            processes=[
                ProcessConfig(
                    name="gnb-oam-lx10",
                    relative_binary="gnb/gnb-oam-lx10",
                    cpu_core="0",
                    log_path="/tmp/oam/log/gnb-oam-lx10-console.log",
                )
            ],
        ),
        "du": mk_server(
            "du",
            processes=[
                ProcessConfig(
                    name="gnb-oam-lx10",
                    relative_binary="gnb/gnb-oam-lx10",
                    cpu_core="0",
                    log_path="/tmp/oam/log/gnb-oam-lx10-console.log",
                )
            ],
        ),
        "dvb": mk_server(
            "dvb",
            processes=[
                ProcessConfig(
                    name="gnb-oam-lx10",
                    relative_binary="gnb/gnb-oam-lx10",
                    cpu_core="0",
                    log_path="/tmp/oam/log/gnb-oam-lx10-console.log",
                )
            ],
        ),
    }


class SSHCommandResult(Dict[str, Any]):
    """Typed dict representing an SSH command result."""


class SSHSession:
    """Thin wrapper around paramiko SSH client for easier cleanup."""

    def __init__(self, conn_info: SSHConnectionInfo, logger: Optional[logging.Logger] = None):
        self.conn_info = conn_info
        self.client: Optional[paramiko.SSHClient] = None
        self.sftp: Optional[paramiko.SFTPClient] = None
        self.logger = logger or logging.getLogger(__name__)

    def __enter__(self) -> "SSHSession":
        self.client = connect_ssh(
            self.conn_info.hostname,
            port=self.conn_info.port,
            username=self.conn_info.username,
            password=self.conn_info.password,
            timeout=self.conn_info.timeout,
        )
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.sftp:
            try:
                self.sftp.close()
            except Exception:
                pass
            self.sftp = None
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None

    def exec_command(self, command: str, timeout: int = 60) -> SSHCommandResult:
        if not self.client:
            raise RuntimeError("SSH connection not established")

        if self.logger:
            self.logger.debug("SSH exec on %s: %s", self.conn_info.hostname, command)

        stdin, stdout, stderr = self.client.exec_command(command, timeout=timeout)
        stdout_data = stdout.read().decode("utf-8", errors="ignore")
        stderr_data = stderr.read().decode("utf-8", errors="ignore")
        exit_status = stdout.channel.recv_exit_status()

        return {
            "command": command,
            "exit_code": exit_status,
            "stdout": _truncate(stdout_data),
            "stderr": _truncate(stderr_data),
        }

    def exec_checked(self, command: str) -> SSHCommandResult:
        result = self.exec_command(command)
        if result["exit_code"] != 0:
            raise RuntimeError(result["stderr"] or f"Board command exited with status {result['exit_code']}")
        return result

    def read_file(self, remote_path: str) -> str:
        if not self.client:
            raise RuntimeError("SSH connection not established")

        if not self.sftp:
            self.sftp = self.client.open_sftp()

        with self.sftp.open(remote_path, "r") as remote_file:
            data = remote_file.read()

        try:
            return data.decode("utf-8")
        except AttributeError:
            # For Python str
            return data


def _truncate(value: str, limit: int = MAX_STREAM_CHARS) -> str:
    if value is None:
        return ""
    value = value.strip()
    if len(value) <= limit:
        return value
    return value[:limit] + f"... <truncated {len(value) - limit} chars>"


class RoleProcessAdmin:
    """Process group manager for logical servers."""

    SUPPORTED_ACTIONS = {"kill_all", "start_all", "restart_all", "status_all"}

    def __init__(
        self,
        config: Optional[Dict[str, ServerProcessGroup]] = None,
        logger: Optional[logging.Logger] = None,
    ):
        self.config = config or _build_default_config()
        self.logger = logger or logging.getLogger(__name__)

    def execute(self, server_id: str, action: str) -> Dict[str, Any]:
        server_id = server_id.lower()
        action = action.lower()
        self.logger.info("role_process_admin: requested action=%s server=%s", action, server_id)
        if server_id not in self.config:
            raise ValueError(f"Unsupported server_id '{server_id}'")
        if action not in self.SUPPORTED_ACTIONS:
            raise ValueError(f"Unsupported action '{action}'")

        server_cfg = self.config[server_id]
        start_time = time.time()
        response: Dict[str, Any] = {
            "server_id": server_id,
            "action": action,
            "timestamp": start_time,
            "results": [],
        }

        if not server_cfg.processes:
            self.logger.warning("role_process_admin: server %s has no configured processes", server_id)
            response["results"].append(
                {
                    "level": "warning",
                    "message": "No processes configured for this server",
                }
            )
            return response

        try:
            self.logger.info(
                "role_process_admin: connecting to %s@%s:%s",
                server_cfg.ssh.username,
                server_cfg.ssh.hostname,
                server_cfg.ssh.port,
            )
            with SSHSession(server_cfg.ssh, logger=self.logger) as session:
                if action == "kill_all":
                    response["results"] = self._kill_processes(session, server_cfg)
                elif action == "start_all":
                    response["results"] = self._start_processes(session, server_cfg)
                elif action == "status_all":
                    response["results"] = self._status_processes(session, server_cfg)
                elif action == "restart_all":
                    kill_results = self._kill_processes(session, server_cfg)
                    start_results = self._start_processes(session, server_cfg)
                    response["results"] = [
                        {"phase": "kill_all", "details": kill_results},
                        {"phase": "start_all", "details": start_results},
                    ]
            self.logger.info("role_process_admin: action=%s finished for %s", action, server_id)
        except Exception as exc:
            self.logger.exception("role_process_admin failure")
            response["error"] = str(exc)
            raise

        response["duration_seconds"] = time.time() - start_time
        return response

    def _kill_processes(
        self, session: SSHSession, server_cfg: ServerProcessGroup
    ) -> List[Dict[str, Any]]:
        results = []
        for process in server_cfg.processes:
            pattern = shlex.quote(process.name)
            command = f"""
                if ! pgrep -x {pattern} >/dev/null; then exit 0; fi
                pkill -TERM -x {pattern} || {{ ! pgrep -x {pattern} >/dev/null || exit 1; }}
                checks=0
                while pgrep -x {pattern} >/dev/null; do
                    if [ "$checks" -ge 50 ]; then echo 'Timed out waiting for {process.name} to exit' >&2; exit 1; fi
                    sleep 0.2
                    checks=$((checks + 1))
                done
                echo 'terminated {process.name}'
            """
            cmd_result = session.exec_checked(command)
            self.logger.info(
                "role_process_admin: kill %s exit=%s stdout=%s stderr=%s",
                process.name,
                cmd_result["exit_code"],
                cmd_result["stdout"],
                cmd_result["stderr"],
            )
            results.append(
                {
                    "process": process.name,
                    "operation": "kill",
                    "ssh_result": cmd_result,
                }
            )
        return results

    def _status_processes(
        self, session: SSHSession, server_cfg: ServerProcessGroup
    ) -> List[Dict[str, Any]]:
        results = []
        for process in server_cfg.processes:
            pattern = shlex.quote(process.name)
            command = f"pgrep -a -x {pattern}"
            cmd_result = session.exec_command(command)
            is_running = cmd_result["exit_code"] == 0 and bool(cmd_result["stdout"])
            self.logger.info(
                "role_process_admin: status %s running=%s stdout=%s stderr=%s",
                process.name,
                is_running,
                cmd_result["stdout"],
                cmd_result["stderr"],
            )
            results.append(
                {
                    "process": process.name,
                    "operation": "status",
                    "running": is_running,
                    "ssh_result": cmd_result,
                }
            )
        return results

    def _start_processes(
        self, session: SSHSession, server_cfg: ServerProcessGroup
    ) -> List[Dict[str, Any]]:
        results = []
        for process in server_cfg.processes:
            version_file = process.version_file or server_cfg.version_file
            version_key = process.version_key or server_cfg.version_key
            curr_version = self._read_curr_version(session, version_file, version_key)
            if not curr_version:
                raise RuntimeError(
                    f"Version key '{version_key}' empty in {version_file} on {server_cfg.ssh.hostname}"
                )

            full_binary_path = os.path.join(curr_version.rstrip("/"), process.relative_binary)
            binary = shlex.quote(full_binary_path)
            log_path = shlex.quote(process.log_path)
            cpu_binding = shlex.quote(str(process.cpu_core))
            log_dir = os.path.dirname(process.log_path)
            pattern = shlex.quote(process.name)
            command = f"""
                if pgrep -x {pattern}; then exit 0; fi
                if [ ! -f {binary} ]; then echo 'Missing board executable' >&2; exit 1; fi
                mkdir -p {shlex.quote(log_dir or ".")} && chmod +x {binary} || exit 1
                nohup taskset -c {cpu_binding} {binary} </dev/null >>{log_path} 2>&1 &
                pid=$!
                sleep 1
                if ! kill -0 "$pid" 2>/dev/null; then echo 'Board process exited during startup' >&2; exit 1; fi
                echo "$pid"
            """
            cmd_result = session.exec_checked(command)
            self.logger.info(
                "role_process_admin: start %s binary=%s exit=%s stdout=%s stderr=%s",
                process.name,
                full_binary_path,
                cmd_result["exit_code"],
                cmd_result["stdout"],
                cmd_result["stderr"],
            )
            results.append(
                {
                    "process": process.name,
                    "operation": "start",
                    "curr_version": curr_version,
                    "binary_path": full_binary_path,
                    "cpu_core": cpu_binding,
                    "log_path": process.log_path,
                    "ssh_result": cmd_result,
                }
            )
        return results

    def _read_curr_version(self, session: SSHSession, version_file: str, version_key: str) -> str:
        file_content = session.read_file(version_file)
        self.logger.debug(
            "role_process_admin: read version file %s (%d bytes)", version_file, len(file_content)
        )
        for raw_line in file_content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(f"{version_key}="):
                return line.split("=", 1)[1].strip()
        raise RuntimeError(f"Key '{version_key}' not found in {version_file}")


ROLE_PROCESS_MANAGER = RoleProcessAdmin()


def handle_role_process_admin(server_id: str, action: str) -> Dict[str, Any]:
    """Convenience wrapper for callers that prefer a functional API."""
    return ROLE_PROCESS_MANAGER.execute(server_id, action)
