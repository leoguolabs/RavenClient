#!/usr/bin/env python3
"""
PLM (Payload Management Unit, 载荷管理单元) test trigger tool.

This tool sends a stub UDP command to OAM. OAM converts it into the internal
PLM_SEND_FILE_REQ event so P_OAM_PLM sends a file that already exists on the
test device. It does not upload or transfer the source file to the device.
"""


import struct
from typing import Dict, Any

if __package__:
    from .runtime_settings import open_udp
else:
    from runtime_settings import open_udp

UDP_PORT = 10030
LOCAL_IPV4_ADDRESS = "172.77.245.111"

MESSAGE_HEADER = b"\xeb\x90"
VERSION = 0b000
TYPE = 0b1
SECONDARY_HEADER_FLAG = 0b0
APID = 0b00110000011
GROUP_FLAG = 0b01
SOURCE_SEQ_COUNT = 0x0000

PLM_TEST_SEND_FILE_REQ = 0x0B01
FILE_TYPE_PLM_TEST = 0xB0
MAX_PLM_FILE_PATH_BYTES = 63
UDP_TIMEOUT_SECONDS = 3.0


def calculate_crc_two_bytes(data: bytes) -> int:
    check_sum = 0
    should_checksum_len = len(data) - 2

    i = 2
    while i < should_checksum_len + 2:
        if i + 1 < should_checksum_len + 2:
            word = (data[i] << 8) | data[i + 1]
        else:
            word = (data[i] << 8) | 0xAA
        check_sum += word
        i += 2

    return ~check_sum & 0xFFFF


class PlmTestSendFileReq:
    def __init__(
        self,
        file_path: str,
        file_type: int = FILE_TYPE_PLM_TEST,
        cmd_id: int = PLM_TEST_SEND_FILE_REQ,
        padding: int = 0xAA,
    ):
        path_bytes = file_path.encode("utf-8")
        if not path_bytes:
            raise ValueError("file_path must not be empty")
        if len(path_bytes) > MAX_PLM_FILE_PATH_BYTES:
            raise ValueError(
                f"file_path is too long: {len(path_bytes)} bytes, max {MAX_PLM_FILE_PATH_BYTES} bytes"
            )
        # OAM only accepts PLM forward file types (0xB0 test, 0xB1-0xB7 reconstruction).
        if not 0xB0 <= file_type <= 0xB7:
            raise ValueError(
                f"file_type 0x{file_type:02X} out of range; expected 0xB0-0xB7"
            )

        self.cmd_id = cmd_id
        self.file_type = file_type
        self.file_path = file_path
        self.file_path_bytes = path_bytes
        self.padding = padding

    def to_bytes(self) -> bytes:
        path_data = self.file_path_bytes.ljust(64, b"\x00")
        # Wire layout: cmdId(2) + fileType(1) + filePath(64) + padding(1)
        return struct.pack("!HB64sB", self.cmd_id, self.file_type, path_data, self.padding)


def create_message(packet: PlmTestSendFileReq) -> bytes:
    payload = packet.to_bytes()
    data_len = len(payload) - 1
    header = struct.pack("!H", 0xEB90)
    header += struct.pack("!H", (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
    header += struct.pack("!H", (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT)
    header += struct.pack("!H", data_len)

    message = header + payload
    crc = calculate_crc_two_bytes(message)
    return message + struct.pack("!H", crc)


def trigger_plm_send_file(
    file_path: str,
    file_type: int = FILE_TYPE_PLM_TEST,
    target_ip: str | None = None,
    port: int = UDP_PORT,
) -> Dict[str, Any]:
    """
    Trigger OAM to send a local test file to PLM.

    Args:
        file_path: Absolute path of a file that already exists on the test device.
        file_type: PLM forward file type (0xB0 test, 0xB1-0xB7 reconstruction).
        target_ip: OAM board IPv4 address to send the trigger command to.
        port: OAM UDP port to send the trigger command to.
    """

    packet = PlmTestSendFileReq(file_path=file_path, file_type=file_type)
    message = create_message(packet)
    udp_socket, target_address = open_udp(LOCAL_IPV4_ADDRESS, port, target_ip=target_ip)

    with udp_socket:
        udp_socket.settimeout(UDP_TIMEOUT_SECONDS)
        bytes_sent = udp_socket.sendto(message, target_address)

    return {
        "status": "success",
        "message": "PLM test send-file trigger sent",
        "command_code": f"0x{PLM_TEST_SEND_FILE_REQ:04X}",
        "plm_full_name": "载荷管理单元",
        "file_type": f"0x{file_type:02X}",
        "target_ip": target_address[0],
        "target_port": target_address[1],
        "file_path": file_path,
        "bytes_sent": bytes_sent,
        "note": "The file must already exist on the test device; this tool does not upload it.",
    }


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Trigger OAM to send an existing local file to PLM.")
    parser.add_argument("file_path", help="Absolute path of the file on the test device")
    parser.add_argument(
        "--file-type",
        type=lambda x: int(x, 0),
        default=FILE_TYPE_PLM_TEST,
        metavar="0xB0-0xB7",
        help="PLM forward file type (0xB0 test, 0xB1-0xB7 reconstruction); default 0xB0",
    )
    parser.add_argument(
        "--target-ip",
        default=LOCAL_IPV4_ADDRESS,
        help=f"OAM board IPv4 address; default {LOCAL_IPV4_ADDRESS}",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=UDP_PORT,
        help=f"OAM UDP port; default {UDP_PORT}",
    )
    args = parser.parse_args()

    print(
        json.dumps(
            trigger_plm_send_file(
                file_path=args.file_path,
                file_type=args.file_type,
                target_ip=args.target_ip,
                port=args.port,
            ),
            indent=2,
            ensure_ascii=False,
        )
    )
