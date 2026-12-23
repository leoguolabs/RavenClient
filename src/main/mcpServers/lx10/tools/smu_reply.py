"""SMU status replies share one workstation port, without transaction IDs."""

import socket
import struct
import threading
import time

if __package__:
    from .runtime_settings import open_udp, port_setting
else:
    from runtime_settings import open_udp, port_setting

FTP_NOTIFICATION_REPLY = 0x01BF
FTP_RESULT_REPLY = 0x01DB
UPGRADE_RESULT_REPLY = 0x340F
REPLY_PORT = 10031
SEND_PORT = 10030
_reply_lock = threading.Lock()


def calculate_crc_two_bytes(data: bytes) -> int:
    """Complement the sum of big-endian words after the sync marker."""
    words = data[2:]
    if len(words) % 2:
        words += b"\xaa"
    return ~sum(word for (word,) in struct.iter_unpack("!H", words)) & 0xFFFF


def parse_status(data: bytes, expected_command: int) -> int:
    # ftpIndiResp_with_padding also carries 32 bytes reserved for the file name.
    payload_size = 36 if expected_command == FTP_NOTIFICATION_REPLY else 4
    if len(data) != 8 + payload_size + 2:
        raise ValueError("Invalid SMU status frame length")
    header, length, command, status = struct.unpack_from("!H4xHHB", data)
    if header not in (0xEB90, 0x1ACF) or length != payload_size - 1 or command != expected_command:
        raise ValueError("Unexpected SMU reply")
    if int.from_bytes(data[-2:], "big") != calculate_crc_two_bytes(data[:-2]):
        raise ValueError("Incorrect SMU checksum")

    # LX10 clears the upgrade response buffer but sets 0xAA explicitly in FTP replies.
    allowed_padding = (0, 0xAA) if command == UPGRADE_RESULT_REPLY else (0xAA,)
    if data[-3] not in allowed_padding:
        raise ValueError("Incorrect SMU padding")
    if command == FTP_NOTIFICATION_REPLY and status not in (0, 0x11):
        raise ValueError("Unknown firmware notification status")
    if command == FTP_RESULT_REPLY and status not in (0, 0x11, 0xFF):
        raise ValueError("Unknown FTP result")
    return status


def exchange(message: bytes, expected_command: int, timeout: float, *, target_ip=None, target_port=None) -> int:
    """Bind before sending and ignore unrelated or malformed replies until the deadline."""
    if type(timeout) not in (int, float) or not 0 < timeout <= 300:
        raise ValueError("Reply timeout must be greater than 0 and at most 300 seconds")
    with _reply_lock:
        reply_port = port_setting("RAVEN_LX10_SMU_REPLY_PORT", REPLY_PORT)
        sock, target = open_udp(SEND_PORT, target_ip=target_ip, target_port=target_port, reply_port=reply_port)
        with sock:
            sock.sendto(message, target)
            deadline = time.monotonic() + timeout
            while (remaining := deadline - time.monotonic()) > 0:
                sock.settimeout(remaining)
                try:
                    data, peer = sock.recvfrom(1024)
                except socket.timeout:
                    break
                if peer[:2] != target[:2]:
                    continue
                try:
                    return parse_status(data, expected_command)
                except ValueError:
                    continue
            raise TimeoutError(f"No valid 0x{expected_command:04X} reply within {timeout} seconds")
