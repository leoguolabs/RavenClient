#!/usr/bin/env python3

import struct
import sys
import time

if __package__:
    from . import smu_reply
else:
    import smu_reply

calculate_crc_two_bytes = smu_reply.calculate_crc_two_bytes
UDP_SEND_PORT = smu_reply.SEND_PORT
UDP_RECEIVE_PORT = smu_reply.REPLY_PORT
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
FTP_FILE_TRANSFER_RESULT_RSP = smu_reply.FTP_RESULT_REPLY  # FTP file transfer result query response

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
    result = smu_reply.parse_status(data, FTP_FILE_TRANSFER_RESULT_RSP)
    return FtpResultQueryRsp(FTP_FILE_TRANSFER_RESULT_RSP, result, 0xAA)


def send_ftp_result_query(timeout=5.0, verbose=True, *, target_ip=None, target_port=None):
    """Query the latest FTP transfer result without confusing it with the notification reply."""
    try:
        code = smu_reply.exchange(
            create_query_message(FtpResultQueryReq()), FTP_FILE_TRANSFER_RESULT_RSP, timeout,
            target_ip=target_ip, target_port=target_port,
        )
        response = FtpResultQueryRsp(FTP_FILE_TRANSFER_RESULT_RSP, code, 0xAA)
        if verbose:
            print(response.get_result_description())
        return True, {
            "cmd_id": f"0x{response.cmd_id:04X}",
            "result_code": f"0x{code:02X}",
            "result_description": response.get_result_description(),
            "raw_result": code,
            "timestamp": time.time(),
            "response_received": True,
        }
    except (OSError, ValueError) as error:
        timed_out = isinstance(error, TimeoutError)
        return False, {
            "error": "timeout" if timed_out else "socket_error",
            "message": str(error),
            "timestamp": time.time(),
            "query_sent": timed_out,
            "response_received": False,
        }


def send_ftp_result_query_mcp(timeout=5.0, verbose=False, *, target_ip=None, target_port=None):
    """
    Send FTP file transfer result query and return MCP format result

    Args:
        timeout: UDP receive timeout in seconds
        verbose: Whether to print debug information

    Returns:
        Dict[str, Any]: MCP format result
    """
    success, result_data = send_ftp_result_query(timeout, verbose, target_ip=target_ip, target_port=target_port)

    if success:
        # Successfully received response
        mcp_result = {
            'status': 'success',
            'message': result_data['result_description'],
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
                'query_sent': result_data.get('query_sent', True),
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
