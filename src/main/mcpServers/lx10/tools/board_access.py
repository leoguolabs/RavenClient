"""SSH and SFTP access to files and processes that live on an LX10 board."""

import os
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from uuid import uuid4

import paramiko

from .runtime_settings import data_path, device_ip, port_setting

DEFAULT_BOARD_CONFIG = "/mnt/data/xml/lx10cfg.dat"


def main_board_host() -> str:
    return os.environ.get("RAVEN_LX10_SSH_HOST") or device_ip()


def connect_ssh(host: str, *, port: int | None = None, username: str | None = None,
                password: str | None = None, timeout: int = 10) -> paramiko.SSHClient:
    if not host:
        raise ValueError("Configure the board SSH host before using this tool")
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    known_hosts = os.environ.get("RAVEN_LX10_KNOWN_HOSTS")
    try:
        if known_hosts:
            client.load_host_keys(known_hosts)
        client.connect(
            hostname=host,
            port=port if port is not None else port_setting("RAVEN_LX10_SSH_PORT", 22),
            username=username or os.environ.get("RAVEN_LX10_SSH_USERNAME", "root"),
            password=password or os.environ.get("RAVEN_LX10_SSH_PASSWORD"),
            key_filename=os.environ.get("RAVEN_LX10_SSH_KEY_FILE") or None,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            channel_timeout=timeout,
        )
    except BaseException:
        client.close()
        raise
    return client


@contextmanager
def board_sftp():
    with connect_ssh(main_board_host()) as client, client.open_sftp() as sftp:
        sftp.get_channel().settimeout(20)
        yield sftp


def local_config_file() -> Path:
    return data_path("ftp_data", "config", "lx10cfg.dat")


def board_config_file() -> str:
    return os.environ.get("RAVEN_LX10_CONFIG_REMOTE_PATH", DEFAULT_BOARD_CONFIG)


def publish_config(local_file: str, remote_file: str) -> None:
    path = PurePosixPath(remote_file)
    if not path.is_absolute() or ".." in path.parts or not path.name:
        raise ValueError("The remote LX10 configuration must be an absolute device file path")
    temporary_file = str(path.with_name(f".{path.name}.{uuid4().hex}.tmp"))
    with board_sftp() as sftp:
        try:
            sftp.put(local_file, temporary_file)
            sftp.posix_rename(temporary_file, remote_file)
        except Exception:
            try:
                sftp.remove(temporary_file)
            except OSError:
                pass
            raise
