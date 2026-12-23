#!/usr/bin/env python3

import struct
import sys

if __package__:
    from . import smu_reply
    from .runtime_settings import open_udp
else:
    import smu_reply
    from runtime_settings import open_udp

# Define constants
UDP_PORT = 10030
INTERFACE_INDEX = 0  # You may need to set this value depending on your system configuration
MESSAGE_HEADER = b'\xeb\x90'
VERSION = 0b000  # 3 bits
TYPE = 0b1  # 1 bit
SECONDARY_HEADER_FLAG = 0b0  # 1 bit
APID = 0b00110000011  # 11 bits
GROUP_FLAG = 0b01  # 2 bits
SOURCE_SEQ_COUNT = 0x0000  # 14 bits
COMMAND_CODE = 0x340E

# Define a structure for the startPacketUpdateReq
class StartPacketUpdateReq:
    def __init__(self, cmd_id, reserve):
        self.cmd_id = cmd_id  # 2 bytes
        self.reserve = reserve  # 8 bytes

    def to_bytes(self):
        return struct.pack('!H8s', self.cmd_id, self.reserve)

def create_query_message(cmd_id=COMMAND_CODE, reserve_data=None):
    if reserve_data is None:
        reserve_data = bytes(8)
    payload = StartPacketUpdateReq(cmd_id, reserve_data).to_bytes()
    packet_id = (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID
    sequence = (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT
    message = struct.pack("!2sHHH", MESSAGE_HEADER, packet_id, sequence, len(payload) - 1) + payload
    return message + struct.pack("!H", smu_reply.calculate_crc_two_bytes(message))


def query_result(timeout):
    code = smu_reply.exchange(create_query_message(), smu_reply.UPGRADE_RESULT_REPLY, timeout)
    # enumReConstructResult is the opposite of enumFTPResult for 0x00 and 0x11.
    # The board initializes g_ApplyUpdateFromSmcUDPResult to 0x22.
    state = {0: "success", 0x11: "in_progress", 0xFF: "failed", 0x22: "initial"}.get(code, "unknown")
    return {"command_id": "0x340F", "result_code": f"0x{code:02X}", "state": state}


def send_upgrade_status_query(cmd_id=COMMAND_CODE, reserve_data=None, verbose=True):
    """Preserve the original fire-and-forget API for callers without a reply endpoint."""
    try:
        message = create_query_message(cmd_id, reserve_data)
        # Send the message
        udp_socket, target_address = open_udp(UDP_PORT)
        udp_socket.sendto(message, target_address)
        if verbose:
            print(f"Sent message to {target_address[0]}:{target_address[1]}")

        return True

    except Exception as e:
        if verbose:
            print(f"Error sending message: {e}")
        return False
    finally:
        if 'udp_socket' in locals():
            udp_socket.close()

def main():
    """Main function for command-line execution"""
    # Send the message using the function
    try:
        success = send_upgrade_status_query()
        if not success:
            sys.exit(1)
    except KeyboardInterrupt:
        print("Stopped sending messages.")
        sys.exit(1)

# Execute main function when script is run directly
if __name__ == "__main__":
    main()
