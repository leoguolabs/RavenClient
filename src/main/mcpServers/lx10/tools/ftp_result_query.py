#!/usr/bin/env python3

import socket
import threading
import struct
import time
import sys
import json
from typing import Tuple, Dict, Any, Optional

if __package__:
    from .runtime_settings import desktop, open_udp, port_setting
else:
    from runtime_settings import desktop, open_udp, port_setting

# Define constants
UDP_SEND_PORT = 10030     # Send port
UDP_RECEIVE_PORT = 10031  # Receive port
_QUERY_LOCK = threading.Lock()
INTERFACE_INDEX = 0  # You may need to set this value depending on your system configuration
MESSAGE_HEADER = b'\xeb\x90'
VERSION = 0b000  # 3 bits
TYPE = 0b1  # 1 bit
SECONDARY_HEADER_FLAG = 0b0  # 1 bit
APID = 0b00110000011  # 11 bits
GROUP_FLAG = 0b01  # 2 bits
SOURCE_SEQ_COUNT = 0x0000  # 14 bits

# FTP Command codes
FTP_FILE_TRANSFER_RESULT_GET = 0x1DA  # FTP file transfer result query
FTP_FILE_TRANSFER_RESULT_RSP = 0x1DB  # FTP file transfer result query response

# FTP Result codes
FTP_SUCCESS = 0x11    # Transfer successful
FTP_DOING = 0x00      # Transfer in progress
FTP_FAIL = 0xFF       # Transfer failed

# Define a structure for the FTP result query request
class FtpResultQueryReq:
    def __init__(self, cmd_id=FTP_FILE_TRANSFER_RESULT_GET, padding=0xAA):
        self.cmd_id = cmd_id      # 2 bytes - command code
        self.padding = padding    # 1 byte - padding byte

    def to_bytes(self):
        return struct.pack('!HB', self.cmd_id, self.padding)

# Define a structure for the FTP result query response
class FtpResultQueryRsp:
    def __init__(self, cmd_id=0, result=0, padding=0):
        self.cmd_id = cmd_id      # 2 bytes - command code
        self.result = result      # 1 byte - result status
        self.padding = padding    # 1 byte - padding byte

    @classmethod
    def from_bytes(cls, data):
        if len(data) < 4:
            raise ValueError("Data too short for FtpResultQueryRsp")

        cmd_id, result, padding = struct.unpack('!HBB', data[:4])
        return cls(cmd_id, result, padding)

    def get_result_description(self):
        """Get result status description"""
        if self.result == FTP_SUCCESS:
            return "Transfer successful / 传输成功"
        elif self.result == FTP_DOING:
            return "Transfer in progress / 传输中"
        elif self.result == FTP_FAIL:
            return "Transfer failed / 传输失败"
        else:
            return f"Unknown status / 未知状态: 0x{self.result:02X}"

# Calculate CRC16 checksum with two bytes (same as other scripts)
def calculate_crc_two_bytes(data):
    check_sum = 0
    should_checksum_len = len(data) - 2

    # Process data two bytes at a time
    i = 2  # Start from the third byte
    while i < should_checksum_len + 2:
        if i + 1 < should_checksum_len + 2:
            word = (data[i] << 8) | data[i + 1]
        else:
            word = (data[i] << 8) | 0xAA
        check_sum += word
        i += 2

    check_sum = ~check_sum & 0xFFFF
    return check_sum

def create_query_message(packet):
    """Create FTP result query message"""
    DATA_PAYLOAD = packet.to_bytes()

    # Define the message header to be sent
    data_len = len(DATA_PAYLOAD) - 1  # Calculate data length in real-time
    header = struct.pack('!H', 0xEB90)  # Identifier
    header += struct.pack('!H', (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
    header += struct.pack('!H', (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT)
    header += struct.pack('!H', data_len)

    # Define the message to be sent
    message = header + DATA_PAYLOAD
    crc = calculate_crc_two_bytes(message)
    message += struct.pack('!H', crc)

    return message

def parse_response_message(data):
    """Parse UDP response message"""
    if len(data) < 10:  # At least need basic data
        raise ValueError("Response data too short")

    # Check if it's standard format (starts with 0xEB90)
    header_id = struct.unpack('!H', data[0:2])[0]

    if header_id == 0xEB90:
        # Standard format: skip header (8 bytes) and parse payload directly
        payload_start = 8
        payload_end = len(data) - 2  # Subtract 2 bytes for CRC

        if payload_end <= payload_start:
            raise ValueError("No payload data in standard format")

        payload_data = data[payload_start:payload_end]
        response = FtpResultQueryRsp.from_bytes(payload_data)

    else:
        # Non-standard format: try to parse command and status from byte 8
        # From observed data: 1A CF 11 83 40 00 00 03 01 DB FF AA AC F4
        # Bytes 8-9: 01 DB (command code), Byte 10: FF (status), Byte 11: AA (padding)
        if len(data) < 12:
            raise ValueError("Response data too short for alternative format")

        cmd_id = struct.unpack('!H', data[8:10])[0]
        result = data[10]
        padding = data[11]

        response = FtpResultQueryRsp(cmd_id, result, padding)

    return response

def send_ftp_result_query(timeout=5.0, verbose=True, *, target_ip=None, target_port=None):
    """
    Send FTP file transfer result query and receive response

    Args:
        timeout: UDP receive timeout in seconds
        verbose: Whether to print debug information

    Returns:
        tuple: (success: bool, result_data: Dict[str, Any])
    """

    # Create FTP result query request instance
    packet = FtpResultQueryReq()

    receive_port = port_setting("RAVEN_LX10_SMU_REPLY_PORT", UDP_RECEIVE_PORT)
    try:
        udp_socket, target_address = open_udp(UDP_SEND_PORT, target_ip=target_ip, target_port=target_port, reply_port=receive_port)
    except OSError as error:
        if desktop():
            return False, {
                "error": "socket_error",
                "message": str(error),
                "timestamp": time.time(),
                "query_sent": False,
                "response_received": False,
            }
        udp_socket, target_address = open_udp(UDP_SEND_PORT, target_ip=target_ip, target_port=target_port, reply_port=0)

    udp_socket.settimeout(timeout)
    try:
        # Send query message
        message = create_query_message(packet)
        udp_socket.sendto(message, target_address)
        if verbose:
            print(f"Sent FTP result query to {target_address[0]}:{target_address[1]}")
            print(f"Query message length: {len(message)} bytes")
            print(f"Waiting for response on port {udp_socket.getsockname()[1]}...")

        # Receive response message
        try:
            deadline = time.monotonic() + timeout
            while True:
                response_data, addr = udp_socket.recvfrom(1024)
                if not desktop() or addr[:2] == target_address[:2]:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout
                udp_socket.settimeout(remaining)
            if verbose:
                print(f"Received response from {addr}")
                print(f"Response length: {len(response_data)} bytes")
                print("Response bytes (hex):", ' '.join(f'{byte:02X}' for byte in response_data))

            # Parse response message
            ftp_response = parse_response_message(response_data)
            if desktop() and ftp_response.cmd_id != FTP_FILE_TRANSFER_RESULT_RSP:
                raise ValueError("Unexpected command in FTP result response")

            result_data = {
                'cmd_id': f"0x{ftp_response.cmd_id:04X}",
                'result_code': f"0x{ftp_response.result:02X}",
                'result_description': ftp_response.get_result_description(),
                'raw_result': ftp_response.result,
                'timestamp': time.time(),
                'response_received': True
            }

            if verbose:
                print(f"Command ID: {result_data['cmd_id']}")
                print(f"Result Code: {result_data['result_code']}")
                print(f"Result: {result_data['result_description']}")

            return True, result_data

        except socket.timeout:
            error_data = {
                'error': 'timeout',
                'message': f'No response received within {timeout} seconds',
                'timestamp': time.time(),
                'response_received': False
            }
            if verbose:
                print(f"Timeout: No response received within {timeout} seconds")
            return False, error_data

    except Exception as e:
        error_data = {
            'error': 'exception',
            'message': str(e),
            'query_sent': False,
            'timestamp': time.time(),
            'response_received': False
        }
        if verbose:
            print(f"Error: {e}")
        return False, error_data
    finally:
        udp_socket.close()

def send_ftp_result_query_mcp(timeout=5.0, verbose=False, *, target_ip=None, target_port=None):
    """
    Send FTP file transfer result query and return MCP format result

    Args:
        timeout: UDP receive timeout in seconds
        verbose: Whether to print debug information

    Returns:
        Dict[str, Any]: MCP format result
    """
    with _QUERY_LOCK:
        success, result_data = send_ftp_result_query(timeout, verbose, target_ip=target_ip, target_port=target_port)

    if success:
        # Successfully received response
        mcp_result = {
            'status': 'success',
            'message': 'FTP result query completed successfully',
            'data': {
                'query_sent': True,
                'response_received': True,
                'ftp_status': {
                    'command_id': result_data['cmd_id'],
                    'result_code': result_data['result_code'],
                    'description': result_data['result_description'],
                    'is_success': result_data['raw_result'] == FTP_SUCCESS,
                    'is_in_progress': result_data['raw_result'] == FTP_DOING,
                    'is_failed': result_data['raw_result'] == FTP_FAIL
                }
            },
            'timestamp': result_data['timestamp']
        }
    else:
        # Query failed or timeout
        mcp_result = {
            'status': 'error',
            'message': f'FTP result query failed: {result_data.get("message", "Unknown error")}',
            'data': {
                'query_sent': True,
                'response_received': result_data.get('response_received', False),
                'error_type': result_data.get('error', 'unknown'),
                'ftp_status': None
            },
            'timestamp': result_data['timestamp']
        }

    return mcp_result

def main():
    """Main function: command line tool"""
    print("=== FTP File Transfer Result Query Tool ===")

    try:
        success, result_data = send_ftp_result_query(timeout=5.0, verbose=True)

        if success:
            print(f"\n✓ Query successful!")
            print(f"FTP Transfer Status: {result_data['result_description']}")
            sys.exit(0)
        else:
            print(f"\n✗ Query failed: {result_data['message']}")
            sys.exit(1)

    except KeyboardInterrupt:
        print("\nStopped by user.")
        sys.exit(1)

if __name__ == "__main__":
    main()
