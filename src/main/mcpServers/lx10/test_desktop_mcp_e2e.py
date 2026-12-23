"""Run the complete LX10 stdio workflow with isolated test network peers."""

import asyncio
import errno
import ftplib
import json
import os
import socket
import socketserver
import struct
import sys
import tarfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import paramiko
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tools.ftp_result_query import FTP_FILE_TRANSFER_RESULT_GET, FTP_FILE_TRANSFER_RESULT_RSP, FTP_SUCCESS
from tools.ftp_result_query import calculate_crc_two_bytes, parse_response_message
from tools.ftp_server import BoardAuthorizer
from pyftpdlib.authorizers import AuthenticationFailed
from tools.runtime_settings import open_udp

ROOT = Path(__file__).resolve().parent
LOOPBACK = "127.0.0.1"
USERNAME = "test-operator"
PASSWORD = "loopback-test-only"


@pytest.mark.parametrize(("channel", "port"), [("SMU", 10030), ("M3", 3001)])
def test_udp_target_precedence(monkeypatch, channel, port):
    for field in ("DEVICE_IP", "SOURCE_IP", f"{channel}_IP", f"{channel}_SOURCE_IP", f"{channel}_PORT"):
        monkeypatch.delenv(f"RAVEN_LX10_{field}", raising=False)

    udp_socket, target = open_udp(port, channel=channel)
    with udp_socket:
        assert target == ("172.77.245.1", port)

    monkeypatch.setenv("RAVEN_LX10_DEVICE_IP", "192.0.2.1")
    udp_socket, target = open_udp(port, channel=channel)
    with udp_socket:
        assert target == ("192.0.2.1", port)

    monkeypatch.setenv(f"RAVEN_LX10_{channel}_IP", "192.0.2.2")
    udp_socket, target = open_udp(port, channel=channel)
    with udp_socket:
        assert target == ("192.0.2.2", port)

    udp_socket, target = open_udp(port, channel=channel, target_ip="192.0.2.3")
    with udp_socket:
        assert target == ("192.0.2.3", port)


def test_board_identity_is_restricted(tmp_path):
    from types import SimpleNamespace

    board = BoardAuthorizer("192.0.2.3")
    board.add_anonymous(str(tmp_path), perm="e")
    with pytest.raises(AuthenticationFailed):
        board.validate_authentication("anonymous", "", SimpleNamespace(remote_ip="192.0.2.4"))
    with pytest.raises(ValueError):
        BoardAuthorizer("0.0.0.0")


def test_ftp_response_validation():
    legacy = bytes.fromhex("1A CF 11 83 40 00 00 03 01 DB FF AA AC F4")
    assert parse_response_message(legacy).result == 0xFF
    for invalid in (legacy[:-2], legacy[:-1] + b"\0", b"\0\0" + legacy[2:]):
        with pytest.raises(ValueError):
            parse_response_message(invalid)


class FakeUdpBoard(asyncio.DatagramProtocol):
    def __init__(self, expected_reply_port=None):
        self.expected_reply_port = expected_reply_port
        self.received = asyncio.Queue()
        self.transport = None
        self.result = FTP_SUCCESS
        self.acknowledgement = 0
        self.upgrade_result = 0x22

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, peer):
        self.received.put_nowait((data, peer))
        if self.expected_reply_port is None or len(data) < 10:
            return
        command = int.from_bytes(data[8:10], "big")
        if command not in (0x01D1, FTP_FILE_TRANSFER_RESULT_GET, 0x340E):
            return

        def send_reply(payload, corrupt=False):
            frame = data[:6] + struct.pack("!H", len(payload) - 1) + payload
            checksum = calculate_crc_two_bytes(frame) ^ int(corrupt)
            self.transport.sendto(frame + struct.pack("!H", checksum), (peer[0], self.expected_reply_port))

        if command == 0x01D1:
            if self.acknowledgement is not None:
                send_reply(struct.pack("!HB32sB", 0x01BF, self.acknowledgement, data[11:43], 0xAA))
        elif command == 0x340E:
            send_reply(struct.pack("!HBB", FTP_FILE_TRANSFER_RESULT_RSP, FTP_SUCCESS, 0xAA))
            send_reply(struct.pack("!HBB", 0x340F, 0, 0), corrupt=True)
            if self.upgrade_result is not None:
                send_reply(struct.pack("!HBB", 0x340F, self.upgrade_result, 0))
        else:
            send_reply(struct.pack("!HB32sB", 0x01BF, 0, bytes(32), 0xAA))
            send_reply(struct.pack("!HBB", 0x340F, 0, 0))
            send_reply(struct.pack("!HBB", FTP_FILE_TRANSFER_RESULT_RSP, self.result, 0xAA))

    async def packet(self):
        data, peer = await asyncio.wait_for(self.received.get(), 8)
        assert peer[0] == LOOPBACK
        return data, peer[1]


class FixtureSftp(paramiko.SFTPServerInterface):
    def __init__(self, server, *, root):
        super().__init__(server)
        self.root = root

    def target(self, path):
        target = (self.root / path.lstrip("/")).resolve()
        if not target.is_relative_to(self.root):
            raise OSError(errno.EACCES, "path outside test fixture")
        return target

    def stat(self, path):
        try:
            return paramiko.SFTPAttributes.from_stat(self.target(path).stat())
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    lstat = stat

    def list_folder(self, path):
        try:
            return [
                paramiko.SFTPAttributes.from_stat(child.stat(), filename=child.name)
                for child in self.target(path).iterdir()
            ]
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def open(self, path, flags, _attr):
        try:
            descriptor = os.open(self.target(path), flags, 0o600)
            handle = paramiko.SFTPHandle(flags)
            if flags & os.O_RDWR:
                handle.readfile = handle.writefile = os.fdopen(descriptor, "r+b")
            elif flags & os.O_WRONLY:
                handle.writefile = os.fdopen(descriptor, "wb")
            else:
                handle.readfile = os.fdopen(descriptor, "rb")
            return handle
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def posix_rename(self, oldpath, newpath):
        try:
            self.target(oldpath).replace(self.target(newpath))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def remove(self, path):
        try:
            self.target(path).unlink()
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)


@contextmanager
def ssh_board(root, known_hosts):
    host_key = paramiko.RSAKey.generate(2048)
    commands = []

    class TestAuth(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL if (username, password) == (USERNAME, PASSWORD) else paramiko.AUTH_FAILED

        def check_channel_request(self, kind, _id):
            return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

        def check_channel_exec_request(self, channel, command):
            commands.append(command.decode())

            def reply():
                try:
                    channel.send(b"fake-board\n")
                    channel.send_exit_status(0)
                    channel.shutdown_write()
                except (EOFError, OSError):
                    pass

            threading.Timer(0.01, reply).start()
            return True

    class Connection(socketserver.BaseRequestHandler):
        def handle(self):
            with paramiko.Transport(self.request) as transport:
                transport.add_server_key(host_key)
                transport.set_subsystem_handler("sftp", paramiko.SFTPServer, FixtureSftp, root=root)
                transport.start_server(server=TestAuth())
                channels = []
                while transport.is_active():
                    channel = transport.accept(0.2)
                    if channel is not None:
                        channels.append(channel)

    with socketserver.ThreadingTCPServer((LOOPBACK, 0), Connection) as server:
        server.daemon_threads = True
        port = server.server_address[1]
        known_hosts.write_text(f"[{LOOPBACK}]:{port} {host_key.get_name()} {host_key.get_base64()}\n")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield port, commands
        finally:
            server.shutdown()
            thread.join()


def available_port(socket_type):
    with socket.socket(socket.AF_INET, socket_type) as sock:
        sock.bind((LOOPBACK, 0))
        return sock.getsockname()[1]


def fixture_file(root, path, content):
    file = root / path.lstrip("/")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content)
    return file


def fetch_firmware(port, packet):
    assert len(packet) == 148
    command, kind, subtype, size, operation, path, padding = struct.unpack("!HBBIB128sB", packet[8:-2])
    assert (command, kind, subtype, operation, padding) == (0x1D1, 0xFF, 0, 0, 0xAA)
    assert path.rstrip(b"\0") == b"/firmware/test.bin"
    with ftplib.FTP() as client:
        client.connect(LOOPBACK, port, timeout=5)
        client.login()
        with pytest.raises(ftplib.error_perm):
            client.storbinary("STOR firmware/test.bin", BytesIO(b"invalid"))
        with pytest.raises(ftplib.error_perm):
            client.retrbinary("RETR logs/private.log", lambda _: None)
        received = BytesIO()
        client.retrbinary("RETR " + path.rstrip(b"\0").decode(), received.write)
        assert len(received.getvalue()) == size
        received.seek(0)
        client.storbinary("STOR upload/returned.bin", received)


def ftp_roundtrip(port):
    with ftplib.FTP() as client:
        client.connect(LOOPBACK, port, timeout=5)
        client.login(USERNAME, PASSWORD)
        client.storbinary("STOR upload/test.txt", BytesIO(b"board transfer"))
        received = BytesIO()
        client.retrbinary("RETR upload/test.txt", received.write)
        assert received.getvalue() == b"board transfer"


@pytest.mark.asyncio
async def test_all_lx10_capabilities_over_stdio(tmp_path):
    data = tmp_path / "workstation"
    device = tmp_path / "board"
    known_hosts = tmp_path / "known_hosts"
    version_file = fixture_file(device, "/opt/running_versions", "FAKE_LX10=0.1.0\n")
    fixture_file(device, "/opt/soft/Version/runVer.cfg", "currVer=/opt/fake-release\n")
    fixture_file(device, "/tmp/oam/log/board.log", "LX10 test board")
    fixture_file(device, "/tmp/xw5gc/core.log", "LX10 fake core")
    for role in ("cucp", "cuup", "du"):
        log_dir = f"/tmp/tmpfs/log/gnb_{role}/gnb_{role}-2026-01-01"
        fixture_file(device, f"{log_dir}/stack.log", "LX10 fake stack")
        fixture_file(device, f"{log_dir}/stack.json", "{}")
    config_file = device / "mnt/data/xml/lx10cfg.dat"
    config_file.parent.mkdir(parents=True)

    reply_port = available_port(socket.SOCK_DGRAM)
    ftp_port = available_port(socket.SOCK_STREAM)
    scpi_commands = []

    async def scpi(reader, writer):
        try:
            scpi_commands.append((await reader.readline()).decode().strip())
            writer.write(b"0 fixture accepted\n")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    loop = asyncio.get_running_loop()
    smu_transport, smu = await loop.create_datagram_endpoint(lambda: FakeUdpBoard(reply_port), local_addr=(LOOPBACK, 0))
    m3_transport, m3 = await loop.create_datagram_endpoint(FakeUdpBoard, local_addr=(LOOPBACK, 0))
    scpi_server = await asyncio.start_server(scpi, LOOPBACK, 0)
    subprocess_log = tmp_path / "subprocess-stderr.log"
    try:
        with ssh_board(device, known_hosts) as (ssh_port, ssh_commands):
            executable = os.environ.get("LX10_MCP_E2E_EXECUTABLE")
            params = StdioServerParameters(
                command=executable or sys.executable,
                args=[] if executable else ["-B", str(ROOT / "main.py")],
                cwd=str(tmp_path),
                env={
                    "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
                    **({"TZ": os.environ["TZ"]} if "TZ" in os.environ else {}),
                    "RAVEN_MCP_DATA_DIR": str(data),
                    "RAVEN_LX10_DEVICE_IP": LOOPBACK,
                    "RAVEN_LX10_SOURCE_IP": LOOPBACK,
                    "RAVEN_LX10_SMU_PORT": str(smu_transport.get_extra_info("sockname")[1]),
                    "RAVEN_LX10_SMU_REPLY_PORT": str(reply_port),
                    "RAVEN_LX10_M3_PORT": str(m3_transport.get_extra_info("sockname")[1]),
                    "RAVEN_LX10_FTP_BIND_IP": LOOPBACK,
                    "RAVEN_LX10_FTP_ANONYMOUS_IP": LOOPBACK,
                    "RAVEN_LX10_FTP_PORT": str(ftp_port),
                    "RAVEN_LX10_FTP_USERNAME": USERNAME, "RAVEN_LX10_FTP_PASSWORD": PASSWORD,
                    "RAVEN_LX10_SCPI_IP": LOOPBACK,
                    "RAVEN_LX10_SCPI_PORT": str(scpi_server.sockets[0].getsockname()[1]),
                    "RAVEN_LX10_SCPI_SOURCE_IP": LOOPBACK,
                    "RAVEN_LX10_SSH_PORT": str(ssh_port), "RAVEN_LX10_SSH_USERNAME": USERNAME,
                    "RAVEN_LX10_SSH_PASSWORD": PASSWORD, "RAVEN_LX10_KNOWN_HOSTS": str(known_hosts),
                    "RAVEN_LX10_CUUP_IP": LOOPBACK, "RAVEN_LX10_DU_IP": LOOPBACK, "RAVEN_LX10_DVB_IP": LOOPBACK,
                },
            )
            with subprocess_log.open("w") as errlog:
                async with stdio_client(params, errlog=errlog) as (read, write):
                    async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=40)) as session:
                        await wait_for_excel_preload(subprocess_log)
                        await exercise_tools(session, smu, m3, ftp_port, config_file, version_file, scpi_commands, ssh_commands)
    finally:
        scpi_server.close()
        await scpi_server.wait_closed()
        smu_transport.close()
        m3_transport.close()


async def wait_for_excel_preload(subprocess_log):
    markers = ("Preloaded Excel ephemeris records:", "Preloaded semi_major_map entries:")
    async with asyncio.timeout(75):
        while not all(marker in subprocess_log.read_text() for marker in markers):
            await asyncio.sleep(0.2)


async def exercise_tools(session, smu, m3, ftp_port, config_file, version_file, scpi_commands, ssh_commands):
    initialized = await session.initialize()
    assert initialized.serverInfo.name == "satellite-control"
    await session.send_ping()
    available = {tool.name for tool in (await session.list_tools()).tools}
    tested = set()

    async def invoke(name, **kwargs):
        result = await session.call_tool(name, kwargs)
        assert not result.isError, (name, result.content)
        data = json.loads(result.content[0].text)
        assert data.get("status") not in ("error", "rejected") and data.get("success", True), (name, data)
        tested.add(name)
        return data

    status = await invoke("satellite_mcp_status")
    assert status["ftp"]["running"]
    await asyncio.to_thread(ftp_roundtrip, ftp_port)

    root = Path(status["ftp"]["ftp_directory"])
    (root / "logs/private.log").write_bytes(b"private")
    firmware = bytes(range(256)) * 4097
    (root / "firmware/test.bin").write_bytes(firmware)
    listing = await invoke("list_ftp_files")
    assert {"file_path": "/firmware/test.bin", "file_size": len(firmware), "is_directory": False} in listing["entries"]
    for invalid in ("../", "/../", "/firmware/../config", "/C:/"):
        assert (await session.call_tool("list_ftp_files", {"path": invalid})).isError
    for invalid in (
        {"file_path": "/firmware/missing.bin"},
        {"file_path": "/firmware/test.bin/"},
        {"file_path": "/logs/private.log"},
        {"file_path": "/firmware/test.bin", "reply_timeout": -1},
        {"file_path": "/firmware/test.bin", "file_size": 1},
        {"file_path": "/firmware/" + "包" * 40},
    ):
        assert (await session.call_tool("send_firmware_download_request", invalid)).isError

    before_send = int(time.time()) - 1_136_073_600
    for tool, args, command in (
        ("send_satellite_ephemeris", {}, 0x0001),
        ("send_satellite_quaternion", {}, 0x0002),
        ("send_gnss_navigation_parameters", {}, 0x0A00),
        ("request_file_recollection", {"file_name": "test.txt"}, 0x0811),
        ("set_file_priority", {"file_type": "remote_sensing_file", "priority_level": 4}, 0x0812),
        ("send_firmware_download_request", {"file_path": "/firmware/test.bin", "reply_timeout": 2}, 0x01D1),
        ("trigger_plm_send_file_test", {"file_path": "/tmp/oam/log/board.log"}, 0x0B01),
        ("trigger_plm_forward_file_test", {"file_name": "board.log"}, 0x0B01),
        ("start_satellite_upgrade", {}, 0x340A),
        ("query_upgrade_status", {"random_string": "test"}, 0x340E),
    ):
        response = await invoke(tool, **args)
        if command == 0x01D1:
            assert response["accepted"] and response["response_received"]
        if command == 0x340E:
            assert response["request_sent"] and not response["response_received"]
            assert response["upgrade_status"] is None
        packet, _ = await smu.packet()
        assert packet.startswith(b"\xeb\x90"), tool
        assert int.from_bytes(packet[6:8], "big") == len(packet) - 11, tool
        assert int.from_bytes(packet[8:10], "big") == command, tool
        assert calculate_crc_two_bytes(packet[:-2]) == int.from_bytes(packet[-2:], "big"), tool
        if command in (0x0001, 0x0002):
            seconds = int.from_bytes(packet[19:23], "big") - 3 if command == 1 else int.from_bytes(packet[10:14], "big")
            assert before_send <= seconds <= int(time.time()) - 1_136_073_600
        if command == 0x0812:
            assert packet[10:16] == bytes([1, 4, 3, 4, 5, 255])
        if command == 0x01D1:
            await asyncio.to_thread(fetch_firmware, ftp_port, packet)
            assert (root / "upload/returned.bin").read_bytes() == firmware
    await invoke("send_tod_broadcast")
    tod = (await m3.packet())[0]
    assert tod.startswith(bytes.fromhex("90 eb 90 eb")) and tod.endswith(bytes.fromhex("1a cf 1a cf"))
    assert sum(tod[:-5]) % 256 == tod[-5]
    await invoke("update_simulation_defaults", auto_start_tasks={
        "tod_broadcast_default": {"parameters": {"interval": 0.5, "decimal_seconds": 750000}}
    })
    await invoke("start_background_task", task_id="tod_broadcast_default")
    tod_start = int(datetime(2024, 3, 17, 23, tzinfo=timezone.utc).timestamp())
    for expected in ((tod_start, 750000), (tod_start + 1, 250000)):
        assert struct.unpack("!II", (await m3.packet())[0][26:34]) == expected
    await invoke("stop_background_task", task_id="tod_broadcast_default")
    ftp_result = await invoke("query_ftp_transfer_result")
    assert ftp_result["data"]["ftp_status"]["is_success"]
    assert (await smu.packet())[1] == smu.expected_reply_port
    results = await asyncio.gather(invoke("query_ftp_transfer_result"), invoke("query_ftp_transfer_result"))
    assert all(result["data"]["response_received"] for result in results)
    for _ in results:
        assert (await smu.packet())[1] == smu.expected_reply_port

    for code, flag in ((0, "is_in_progress"), (0xFF, "is_failed")):
        smu.result = code
        result = await invoke("query_ftp_transfer_result")
        assert result["data"]["ftp_status"][flag]
        assert not result["data"]["ftp_status"]["is_success"]
        await smu.packet()
    smu.result = FTP_SUCCESS
    for ack in (0x11, None):
        smu.acknowledgement = ack
        reply = await session.call_tool("send_firmware_download_request", {
            "file_path": "/firmware/test.bin", "reply_timeout": 0.25
        })
        assert reply.isError and reply.structuredContent["request_sent"]
        assert reply.structuredContent["accepted"] is (None if ack is None else False)
        assert reply.structuredContent["response_received"] == (ack is not None)
        await smu.packet()
    smu.acknowledgement = 0
    for code, state in ((0x22, "initial"), (0x11, "in_progress"), (0xFF, "failed"), (0, "success"), (0x77, "unknown")):
        smu.upgrade_result = code
        upgrade = await invoke("query_upgrade_status", random_string="", reply_timeout=1)
        assert upgrade["response_received"] and upgrade["upgrade_status"]["state"] == state
        assert (await smu.packet())[1] == smu.expected_reply_port
    smu.upgrade_result = None
    unanswered = await session.call_tool("query_upgrade_status", {"random_string": "", "reply_timeout": 0.25})
    assert unanswered.isError and unanswered.structuredContent["request_sent"]
    assert unanswered.structuredContent["upgrade_status"] is None
    await smu.packet()
    health = await invoke("satellite_health_check", target_ip=LOOPBACK)
    assert health["connectivity"]["status"] == "reachable"
    assert (await smu.packet())[1] == smu.expected_reply_port
    assert (await session.call_tool("start_background_task", {"task_id": "navigation_default", "replay": True})).isError
    await invoke("start_background_task", task_id="ephemeris_default", replay=True)
    first_second = int((datetime(2025, 5, 2, 14) - datetime(2006, 1, 1)).total_seconds())
    for offset in range(2):
        simulated, _ = await smu.packet()
        assert simulated[8:10] == bytes.fromhex("00 01")
        assert int.from_bytes(simulated[19:23], "big") == first_second + offset
    await invoke("stop_background_task", task_id="ephemeris_default")
    for name, command in (
        ("send_satellite_ephemeris", 0x0001),
        ("send_satellite_quaternion", 0x0002),
        ("send_gnss_navigation_parameters", 0x0A00),
    ):
        running = await invoke(name, continuous_send=True, interval=0.5)
        for _ in range(2):
            frame, _ = await smu.packet()
            assert int.from_bytes(frame[8:10], "big") == command
        await invoke("stop_background_task", task_id=running["task_id"])
    assert (await session.call_tool("send_satellite_quaternion", {"continuous_send": True, "interval": 0})).isError
    await invoke("get_simulation_defaults", random_string="test")
    assert (await session.call_tool("update_simulation_defaults", {"auto_start_tasks": {"navigation_default": None}})).isError
    await invoke("update_simulation_defaults", auto_start_tasks={"navigation_default": {"parameters": {"interval": 0.1}}})
    await invoke("start_background_task", task_id="navigation_default")
    assert (await smu.packet())[0]
    task = await invoke("get_task_status", task_id="navigation_default")
    assert task["task_status"]["parameters"]["interval"] == 0.1
    await invoke("list_background_tasks", random_string="test")
    await invoke("stop_background_task", task_id="navigation_default")
    await invoke(
        "schedule_background_task", task_id="fixture-scheduled", task_type="navigation",
        scheduled_time=(datetime.now() + timedelta(minutes=1)).isoformat(), parameters={"interval": 0.1},
    )
    await invoke("list_scheduled_tasks", random_string="test")
    await invoke("cancel_scheduled_task", task_id="fixture-scheduled")
    await invoke(
        "schedule_background_task", task_id="fixture-trigger", task_type="tod_broadcast",
        scheduled_time=(datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(), parameters={"interval": 10},
    )
    assert (await m3.packet())[0].startswith(bytes.fromhex("90 eb 90 eb"))
    triggered = await invoke("get_task_status", task_id="fixture-trigger")
    assert triggered["task_status"]["status"] == "running"
    stopped = await invoke("stop_all_background_tasks", random_string="test")
    assert stopped["stopped_count"] == 1

    assert (await invoke("get_ftp_server_status", random_string="test"))["ftp_server"]["running"]
    script = await invoke(
        "execute_python_code",
        code="import math\nresult = await mcp_tools.call_async('satellite_health_check')\n"
             "ftp = await mcp_tools.call_async('get_ftp_server_status')\n"
             "assert mcp_tools.parse_result(ftp)['ftp_server']['running']\n"
             "print(math.sqrt(9))\n__result__ = mcp_tools.parse_result(result)['connectivity']['status']",
    )
    assert script["executed"] and script["stdout"] == "3.0\n"
    await invoke("send_fading_slide_trigger_mode", mode=0)
    assert scpi_commands == ["FADing:SLIDe:TRIGger:MODE 0"]

    start = (datetime.now(timezone.utc) + timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
    for tool, args in (
        ("generate_lx10_config", {"verbose": False}),
        ("generate_lx10_config_custom_start", {"start_time_utc": start, "verbose": False}),
        ("generate_lx10_config_custom_multi", {"base_start_utc": start, "tasks": [{"task_name": "fixture", "duration_minutes": 5}], "verbose": False}),
    ):
        file_info = await invoke(tool, **args)
        assert config_file.read_bytes() == Path(file_info["output_path"]).read_bytes()
        assert config_file.stat().st_size > 0
    await invoke("verify_lx10_config")
    versions = await invoke("get_version_info")
    assert versions["data"]["raw_content"] == version_file.read_text()
    await invoke("get_log_components_info")
    for action in ("status_all", "start_all", "kill_all", "restart_all"):
        await invoke("role_process_admin", server_id="cucp", action=action)
    assert any("pgrep" in command for command in ssh_commands)

    metadata = {
        "current_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "issue_description": "isolated test", "environment_info": "loopback", "service_name": "raven",
    }
    for tool, args in (
        ("collect_logs_by_hardware_async", {"hardware_list": ["BPO1-D2000_1"]}),
        ("collect_logs_by_software_async", {"software_list": ["MAIN_OAM"], "output_dir": "/opt/soft/Satellite_McpServer/ftp_data/logs"}),
        ("collect_all_logs_async", {}),
    ):
        task = await invoke(tool, **metadata, **args)
        for _ in range(120):
            state = (await invoke("get_task_status", task_id=task["task_id"]))["task_status"]
            if state["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.25)
        assert state["status"] == "completed", (tool, state)
        assert Path(state["result"]["archive_path"]).is_relative_to(root / "logs")
        with tarfile.open(state["result"]["archive_path"]) as archive:
            assert any(name.endswith(".log") for name in archive.getnames()), tool

    resources = (await session.list_resources()).resources
    assert resources
    for resource in resources:
        reply = await session.read_resource(resource.uri)
        assert reply.contents[0].text
    await invoke("start_background_task", task_id="quaternion_default")
    restart = await invoke("satellite_mcp_restart")
    assert restart["status"] == "restarted" and restart["background_tasks_stopped"] == 1
    await asyncio.to_thread(ftp_roundtrip, ftp_port)
    assert (await invoke("satellite_mcp_shutdown"))["status"] == "shutting_down"
    assert not (await invoke("satellite_mcp_status"))["ftp"]["running"]
    assert (await session.call_tool("send_firmware_download_request", {"file_path": "/firmware/test.bin"})).isError
    with socket.socket() as occupied:
        occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        occupied.bind((LOOPBACK, ftp_port))
        occupied.listen()
        assert (await session.call_tool("satellite_mcp_restart", {})).isError
        failed = await invoke("satellite_mcp_status")
        assert not failed["ftp"]["running"] and failed["ftp"]["error"]
    await invoke("satellite_mcp_restart")
    await asyncio.to_thread(ftp_roundtrip, ftp_port)
    await invoke("satellite_mcp_shutdown")
    assert tested == available, {"unverified": available - tested, "unlisted": tested - available}
