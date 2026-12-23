#!/usr/bin/env python3
"""Workstation entry point for the LX10 stdio MCP."""

import asyncio
import json
import multiprocessing
import os
import shutil
import sys
import time
from pathlib import Path
from typing import TextIO

import anyio
from mcp.server import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server
from mcp.types import AnyUrl, CallToolResult, TextContent, Tool


def prepare_data(root: Path, assets: Path) -> None:
    config_path = root / "config" / "mcp_config.json"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    if not config_path.exists():
        shutil.copyfile(assets / "config" / "mcp_config.json", config_path)

    ftp_root = root / "ftp_data"
    for folder in ("upload", "download", "firmware", "config", "telemetry", "logs", "ephemeris_sim_data"):
        (ftp_root / folder).mkdir(parents=True, exist_ok=True)
    for source in (assets / "docs" / "ephemeris").glob("*"):
        destination = ftp_root / "ephemeris_sim_data" / source.name
        if source.is_file() and not destination.exists():
            shutil.copyfile(source, destination)


async def serve(protocol_output: TextIO) -> None:
    from tool_service import Lx10ToolService
    from tools import runtime_settings

    probe = os.environ.get("RAVEN_MCP_PROBE") == "1"
    version = os.environ.get("RAVEN_MCP_VERSION", "1.0.0")
    if not probe:
        prepare_data(runtime_settings.data_path(), runtime_settings.ASSET_ROOT)
    runtime = Lx10ToolService(probe=probe)
    server = Server("satellite-control", version=version)

    def status() -> dict:
        return {
            "status": "healthy",
            "server": "satellite-control",
            "version": version,
            "uptime": time.time() - runtime._start_time,
            "background_tasks": len(runtime.task_controller.list_tasks()),
            "data_dir": str(runtime_settings.data_path()),
            "ftp": runtime.ftp_server.get_status() if runtime.ftp_server else None,
        }

    def stop_services() -> int:
        runtime.task_controller._stop_scheduler()
        stopped = runtime.task_controller.stop_all_tasks()
        if runtime.ftp_server:
            runtime.ftp_server.stop_server()
        return stopped

    def start_services() -> None:
        if runtime.ftp_server and not runtime.ftp_server.start_server():
            raise RuntimeError(f"FTP restart failed: {runtime.ftp_server.last_error}")
        runtime._initialize_default_tasks()
        runtime.task_controller.load_scheduled_tasks_from_config()
        runtime.task_controller._start_scheduler()

    service_tools = {
        "satellite_mcp_status": "Return the local LX10 stdio process status, data directory, and FTP status.",
        "satellite_mcp_restart": "Restart the local LX10 background tasks and FTP service.",
        "satellite_mcp_shutdown": "Stop the local LX10 background tasks, scheduler, and FTP service.",
    }

    @server.list_tools()
    async def list_tools():
        return [
            *(await runtime._get_tool_list()),
            *(
                Tool(name=name, description=description, inputSchema={"type": "object", "properties": {}})
                for name, description in service_tools.items()
            ),
        ]

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict):
        if probe:
            raise ValueError("Tool execution is disabled during the MCP installation check")
        if name in service_tools:
            if name != "satellite_mcp_status":
                stopped = stop_services()
                if name == "satellite_mcp_restart":
                    start_services()
                return [TextContent(type="text", text=json.dumps({
                    "status": "restarted" if name == "satellite_mcp_restart" else "shutting_down",
                    "background_tasks_stopped": stopped,
                }))]
            return [TextContent(type="text", text=json.dumps(status()))]
        content = [TextContent.model_validate(item) for item in await runtime._execute_tool(name, arguments)]
        payload = json.loads(content[0].text)
        return CallToolResult(
            content=content,
            structuredContent=payload,
            isError=payload.get("status") in {"error", "rejected"} or payload.get("success") is False,
        )

    @server.list_resources()
    async def list_resources():
        return await runtime._get_resource_list()

    @server.read_resource()
    async def read_resource(uri: AnyUrl):
        return [
            ReadResourceContents(content=item["text"], mime_type=item["mimeType"])
            for item in await runtime._read_resource(str(uri))
        ]

    try:
        if not probe and runtime.ftp_server:
            runtime.ftp_server.start_server()
        async with stdio_server(stdout=anyio.wrap_file(protocol_output)) as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    finally:
        stop_services()


def main() -> None:
    os.environ.setdefault("RAVEN_MCP_DATA_DIR", str(Path.home() / ".raven" / "lx10-satellite"))
    # Preserve the MCP pipe even when tool code or a native dependency prints.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1) as protocol_output:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        asyncio.run(serve(protocol_output))


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
