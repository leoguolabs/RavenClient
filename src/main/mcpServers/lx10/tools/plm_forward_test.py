#!/usr/bin/env python3
"""
PLM forward-file test trigger tool (simulate SMU -> baseband -> PLM).

Workflow this tool supports:
  1. The tester manually places a file under /tmp/oam/log/ on the device.
  2. This tool plays the role of the SMU and sends a UDP command to OAM,
     triggering the baseband to forward that already-present file to PLM
     (载荷管理单元) via the internal PLM_SEND_FILE_REQ event.

Unlike a real SMU upgrade flow, no FTP/SMC file transfer happens here; the file
must already exist on the device. Compared to plm_test.trigger_plm_send_file,
this tool defaults the path to /tmp/oam/log/ and lets the tester pick a real PLM
reconstruction file type (0xB1-0xB7) instead of the fixed 0xB0 test type.
"""

import os
from typing import Dict, Any

from . import plm_test

# Directory where the tester is expected to drop the file beforehand.
DEFAULT_PLM_LOG_DIR = "/tmp/oam/log"
DEFAULT_PLM_FILE_NAME = "plm_test.bin"

# Default forward file type: boot reconstruction (baseband -> PLM).
DEFAULT_FORWARD_FILE_TYPE = 0xB1

# Human-readable names for the supported PLM forward file types.
PLM_FORWARD_FILE_TYPES = {
    0xB0: "PLM测试文件",
    0xB1: "PLM重构-boot",
    0xB2: "PLM重构-设备树(dtb)",
    0xB3: "PLM重构-内核(kernel)",
    0xB4: "PLM重构-文件系统(fs)",
    0xB5: "PLM重构-K7",
    0xB6: "PLM重构-预留",
    0xB7: "手机B重构(基带->PLM)",
}


def resolve_file_path(file_name: str = None) -> str:
    """
    Resolve the on-device file path.

    Args:
        file_name: Either a bare filename (joined under /tmp/oam/log/) or an
                   absolute path. When omitted, defaults to
                   /tmp/oam/log/plm_test.bin.
    """
    if not file_name:
        return os.path.join(DEFAULT_PLM_LOG_DIR, DEFAULT_PLM_FILE_NAME)
    if file_name.startswith("/"):
        return file_name
    return os.path.join(DEFAULT_PLM_LOG_DIR, file_name)


def trigger_plm_forward_file(
    file_name: str = None,
    file_type: int = DEFAULT_FORWARD_FILE_TYPE,
    target_ip: str | None = None,
) -> Dict[str, Any]:
    """
    Simulate the SMU instructing the baseband to forward a local file to PLM.

    Args:
        file_name: Bare filename under /tmp/oam/log/ or an absolute path.
                   Defaults to /tmp/oam/log/plm_test.bin. The file must already
                   exist on the device (placed there by the tester).
        file_type: PLM forward file type, 0xB0-0xB7. Defaults to 0xB1 (boot).
        target_ip: OAM board IPv4 address. Defaults to the main control board.
    """
    if not 0xB0 <= file_type <= 0xB7:
        raise ValueError(f"file_type 0x{file_type:02X} out of range; expected 0xB0-0xB7")

    file_path = resolve_file_path(file_name)

    result = plm_test.trigger_plm_send_file(
        file_path=file_path,
        file_type=file_type,
        target_ip=target_ip,
    )
    result["message"] = "Simulated SMU -> baseband -> PLM forward trigger sent"
    result["file_type_name"] = PLM_FORWARD_FILE_TYPES.get(file_type, "未知")
    result["note"] = (
        "Place the file under /tmp/oam/log/ on the device first; "
        "this tool does not upload it."
    )
    return result


if __name__ == "__main__":
    import argparse
    import json

    parser = argparse.ArgumentParser(
        description="Simulate SMU instructing the baseband to forward a local file to PLM."
    )
    parser.add_argument(
        "file_name",
        nargs="?",
        default=None,
        help="Filename under /tmp/oam/log/ or an absolute path "
        "(default: /tmp/oam/log/plm_test.bin)",
    )
    parser.add_argument(
        "--file-type",
        type=lambda x: int(x, 0),
        default=DEFAULT_FORWARD_FILE_TYPE,
        help="PLM forward file type 0xB0-0xB7 (default: 0xB1)",
    )
    parser.add_argument(
        "--target-ip",
        default=plm_test.LOCAL_IPV4_ADDRESS,
        help=f"OAM board IPv4 address (default: {plm_test.LOCAL_IPV4_ADDRESS})",
    )
    args = parser.parse_args()

    print(
        json.dumps(
            trigger_plm_forward_file(
                file_name=args.file_name,
                file_type=args.file_type,
                target_ip=args.target_ip,
            ),
            indent=2,
            ensure_ascii=False,
        )
    )
