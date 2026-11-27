"""Device targets and mutable paths for both server transports."""

import os
import socket
from pathlib import Path

ASSET_ROOT = Path(__file__).resolve().parents[1]


def desktop() -> bool:
    return bool(os.environ.get("RAVEN_MCP_DATA_DIR"))


def data_path(*parts: str) -> Path:
    return Path(os.environ.get("RAVEN_MCP_DATA_DIR") or ASSET_ROOT).joinpath(*parts)


def device_ip(default: str | None = None) -> str:
    target = os.environ.get("RAVEN_LX10_DEVICE_IP") if desktop() else default
    if not target:
        raise ValueError("Configure the LX10 device IP (RAVEN_LX10_DEVICE_IP) before using device tools")
    return target


def port_setting(name: str, default: int) -> int:
    value = int(os.environ.get(name, default)) if desktop() else default
    if not 1 <= value <= 65535:
        raise ValueError(f"{name} must be a port from 1 to 65535")
    return value


def open_udp(
    default_ip: str,
    default_port: int,
    *,
    channel: str = "SMU",
    target_ip: str | None = None,
    reply_port: int | None = None,
) -> tuple[socket.socket, tuple]:
    if desktop():
        target_ip = target_ip or os.environ.get(f"RAVEN_LX10_{channel}_IP") or device_ip()
        target_port = port_setting(f"RAVEN_LX10_{channel}_PORT", default_port)
        source_ip = os.environ.get(f"RAVEN_LX10_{channel}_SOURCE_IP") or os.environ.get("RAVEN_LX10_SOURCE_IP")
        family, _, _, _, target_address = socket.getaddrinfo(target_ip, target_port, type=socket.SOCK_DGRAM)[0]
    else:
        family, target_address = socket.AF_INET, (target_ip or default_ip, default_port)
        source_ip = None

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
