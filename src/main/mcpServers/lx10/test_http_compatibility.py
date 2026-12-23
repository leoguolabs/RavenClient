"""Compatibility checks that keep working after the LX10 HTTP service is retired."""

import hashlib
import json
import socket
import time
from pathlib import Path

import pytest

from tools import ftp_result_query
from tools.ftp_server import SatelliteFTPServer

# Only schema names/types, synthetic arguments and wire hashes are retained.
# HTTP schema defaults contain service-specific paths and credentials.
BASELINE = json.loads(Path(__file__).with_name("test_http_baseline.json").read_text(encoding="utf-8"))


@pytest.fixture
def local_service(tmp_path, monkeypatch):
    monkeypatch.setenv("RAVEN_MCP_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RAVEN_LX10_DEVICE_IP", "127.0.0.1")
    for channel in ("SMU", "M3"):
        monkeypatch.setenv(f"RAVEN_LX10_{channel}_IP", "127.0.0.1")
        monkeypatch.setenv(f"RAVEN_LX10_{channel}_SOURCE_IP", "127.0.0.1")

    from tool_service import Lx10ToolService

    return Lx10ToolService(probe=True)


@pytest.mark.asyncio
async def test_http_input_contract(local_service):
    schemas = {tool.name: tool.inputSchema for tool in await local_service._get_tool_list()}
    for name, expected in BASELINE["tools"].items():
        actual = schemas[name]
        assert set(actual.get("required", [])) == set(expected.get("required", [])), name
        for field, kind in expected["properties"].items():
            assert actual["properties"][field]["type"] == kind, (name, field)


@pytest.mark.asyncio
async def test_http_wire_compatibility(local_service, tmp_path, monkeypatch):
    """Freeze the clock and capture bytes before sendto. No packets leave this test."""
    frames = []

    def capture(sock, data, destination):
        assert sock.type == socket.SOCK_DGRAM and destination[0] == "127.0.0.1"
        frames.append(data)
        return len(data)

    monkeypatch.setattr(socket.socket, "sendto", capture)
    monkeypatch.setattr(time, "time", lambda: BASELINE["unix_time"])
    (tmp_path / "firmware").mkdir()
    (tmp_path / "firmware/test.bin").write_bytes(bytes(range(256)) * 4097)
    local_service.ftp_server = SatelliteFTPServer("127.0.0.1", 0, str(tmp_path), anonymous=False)
    # The stdio E2E test covers a live FTP listener. Here only the size check and packet matter.
    local_service.ftp_server.running = True

    for name, sample in BASELINE["datagrams"].items():
        if name == "query_ftp_transfer_result":
            # The legacy dispatcher implemented this query without advertising it in tools/list.
            packet = ftp_result_query.create_query_message(ftp_result_query.FtpResultQueryReq())
        else:
            frames.clear()
            response = await local_service._execute_tool(name, sample["arguments"])
            assert json.loads(response[0]["text"])["status"] == "success", name
            assert len(frames) == 1, name
            packet = frames[0]
        assert len(packet) == sample["size"], name
        assert hashlib.sha256(packet).hexdigest() == sample["sha256"], name
