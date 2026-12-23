"""Workstation network settings and mutable paths for the LX10 stdio server."""

import os
import socket
from pathlib import Path

ASSET_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_UDP_TARGET_IP = "172.77.245.1"
# P_OAM_Udp_SMC.c subtracts the UTC 2006-01-01 epoch from Unix time.
BEIDOU_EPOCH_DIFF = 1_136_073_600


def desktop() -> bool:
    return bool(os.environ.get("RAVEN_MCP_DATA_DIR"))


def data_path(*parts: str) -> Path:
    return Path(os.environ.get("RAVEN_MCP_DATA_DIR") or ASSET_ROOT).joinpath(*parts)


def device_ip(default: str | None = None) -> str:
    target = os.environ.get("RAVEN_LX10_DEVICE_IP") or default
    if not target:
        raise ValueError("Configure the LX10 device IP (RAVEN_LX10_DEVICE_IP) before using device tools")
    return target


def port_setting(name: str, default: int) -> int:
    value = int(os.environ.get(name, default))
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be a port from 1 to 65535")
    return value


def udp_target(default_port: int, channel: str, target_ip: str | None = None, target_port: int | None = None):
    host = target_ip or os.environ.get(f"RAVEN_LX10_{channel}_IP") or device_ip(DEFAULT_UDP_TARGET_IP)
    port = target_port if target_port is not None else port_setting(f"RAVEN_LX10_{channel}_PORT", default_port)
    if not 1 <= port <= 65535:
        raise ValueError("The UDP destination port must be from 1 to 65535")
    return host, port


def open_udp(
    default_port: int,
    *,
    channel: str = "SMU",
    target_ip: str | None = None,
    reply_port: int | None = None,
    target_port: int | None = None,
) -> tuple[socket.socket, tuple]:
    target_ip, target_port = udp_target(default_port, channel, target_ip, target_port)
    source_ip = os.environ.get(f"RAVEN_LX10_{channel}_SOURCE_IP") or os.environ.get("RAVEN_LX10_SOURCE_IP")
    family, _, _, _, target_address = socket.getaddrinfo(target_ip, target_port, type=socket.SOCK_DGRAM)[0]

    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        if source_ip or reply_port is not None:
            local_address = socket.getaddrinfo(
                source_ip, reply_port or 0, family, socket.SOCK_DGRAM, flags=socket.AI_PASSIVE
            )[0][4]
            sock.bind(local_address)
    except BaseException:
        sock.close()
        raise
    return sock, target_address
