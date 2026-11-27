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
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

import paramiko
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from tools.ftp_result_query import FTP_FILE_TRANSFER_RESULT_GET, FTP_FILE_TRANSFER_RESULT_RSP, FTP_SUCCESS
from tools.ftp_result_query import calculate_crc_two_bytes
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


class FakeUdpBoard(asyncio.DatagramProtocol):
    def __init__(self, expected_reply_port=None):
        self.expected_reply_port = expected_reply_port
        self.received = asyncio.Queue()
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, peer):
        self.received.put_nowait((data, peer))
        if self.expected_reply_port is None or len(data) < 10:
            return
        if int.from_bytes(data[8:10], "big") != FTP_FILE_TRANSFER_RESULT_GET:
            return
        reply = data[:6] + struct.pack("!HHBB", 3, FTP_FILE_TRANSFER_RESULT_RSP, FTP_SUCCESS, 0xAA)
        reply += struct.pack("!H", calculate_crc_two_bytes(reply))
        self.transport.sendto(reply, (peer[0], self.expected_reply_port))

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
        fixture_file(device, f"/tmp/tmpfs/log/gnb_{role}/gnb_{role}-2026-01-01/stack.log", "LX10 fake stack")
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
                    "RAVEN_MCP_DATA_DIR": str(data),
                    "RAVEN_LX10_DEVICE_IP": LOOPBACK,
                    "RAVEN_LX10_SOURCE_IP": LOOPBACK,
                    "RAVEN_LX10_SMU_PORT": str(smu_transport.get_extra_info("sockname")[1]),
                    "RAVEN_LX10_SMU_REPLY_PORT": str(reply_port),
                    "RAVEN_LX10_M3_PORT": str(m3_transport.get_extra_info("sockname")[1]),
                    "RAVEN_LX10_FTP_BIND_IP": LOOPBACK,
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
                        await exercise_tools(session, smu, m3, ftp_port, config_file, version_file, scpi_commands, ssh_commands)
                        await wait_for_excel_preload(subprocess_log)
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

    for tool, args in (
        ("send_satellite_ephemeris", {}),
        ("send_satellite_quaternion", {}),
        ("send_gnss_navigation_parameters", {}),
        ("request_file_recollection", {"file_name": "test.txt"}),
        ("set_file_priority", {}),
        ("send_firmware_download_request", {"file_path": "/upload/test.txt", "file_size": 14}),
        ("trigger_plm_send_file_test", {"file_path": "/tmp/oam/log/board.log"}),
        ("trigger_plm_forward_file_test", {"file_name": "board.log"}),
        ("start_satellite_upgrade", {}),
        ("query_upgrade_status", {"random_string": "test"}),
    ):
        await invoke(tool, **args)
        packet, _ = await smu.packet()
        assert packet.startswith(b"\xeb\x90"), tool
    await invoke("send_tod_broadcast")
    assert (await m3.packet())[0]
    ftp_result = await invoke("query_ftp_transfer_result")
    assert ftp_result["data"]["ftp_status"]["is_success"]
    assert (await smu.packet())[1] == smu.expected_reply_port
    results = await asyncio.gather(invoke("query_ftp_transfer_result"), invoke("query_ftp_transfer_result"))
    assert all(result["data"]["response_received"] for result in results)
    for _ in results:
        assert (await smu.packet())[1] == smu.expected_reply_port

    health = await invoke("satellite_health_check", target_ip=LOOPBACK)
    assert health["connectivity"]["status"] == "reachable"
    assert (await smu.packet())[1] == smu.expected_reply_port
    await invoke("get_simulation_defaults", random_string="test")
    await invoke("update_simulation_defaults", auto_start_tasks={"navigation_default": {"parameters": {"interval": 0.1}}})
    await invoke("start_background_task", task_id="navigation_default")
    assert (await smu.packet())[0]
    await invoke("get_task_status", task_id="navigation_default")
    await invoke("list_background_tasks", random_string="test")
    await invoke("stop_background_task", task_id="navigation_default")
    await invoke(
        "schedule_background_task", task_id="fixture-scheduled", task_type="navigation",
        scheduled_time=(datetime.now() + timedelta(minutes=1)).isoformat(), parameters={"interval": 0.1},
    )
    await invoke("list_scheduled_tasks", random_string="test")
    await invoke("cancel_scheduled_task", task_id="fixture-scheduled")
    await invoke("stop_all_background_tasks", random_string="test")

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
        ("collect_logs_by_software_async", {"software_list": ["MAIN_OAM"]}),
        ("collect_all_logs_async", {}),
    ):
        task = await invoke(tool, **metadata, **args)
        for _ in range(120):
            state = (await invoke("get_task_status", task_id=task["task_id"]))["task_status"]
            if state["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.25)
        assert state["status"] == "completed", (tool, state)
        with tarfile.open(state["result"]["archive_path"]) as archive:
            assert any(name.endswith(".log") for name in archive.getnames()), tool

    resources = (await session.list_resources()).resources
    assert resources
    for resource in resources:
        reply = await session.read_resource(resource.uri)
        assert reply.contents[0].text
    assert (await invoke("satellite_mcp_restart"))["status"] == "restarted"
    await asyncio.to_thread(ftp_roundtrip, ftp_port)
    assert (await invoke("satellite_mcp_shutdown"))["status"] == "shutting_down"
    assert not (await invoke("satellite_mcp_status"))["ftp"]["running"]
    assert tested == available, {"unverified": available - tested, "unlisted": tested - available}
