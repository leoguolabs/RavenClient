#!/usr/bin/env python3

import struct
import time
import sys

if __package__:
    from .runtime_settings import open_udp
else:
    from runtime_settings import open_udp

# Define constants
UDP_PORT = 10030
LOCAL_IPV4_ADDRESS = '172.77.245.111'  # Please change this IP address according to your environment.
INTERFACE_INDEX = 0  # You may need to set this value depending on your system configuration
MESSAGE_HEADER = b'\xeb\x90'
VERSION = 0b000  # 3 bits
TYPE = 0b1  # 1 bit
SECONDARY_HEADER_FLAG = 0b0  # 1 bit
APID = 0b00110000011  # 11 bits
GROUP_FLAG = 0b01  # 2 bits
SOURCE_SEQ_COUNT = 0x0000  # 14 bits
COMMAND_CODE = 0x340E  # Example command code

# Define a structure for the startPacketUpdateReq
class StartPacketUpdateReq:
    def __init__(self, cmd_id, reserve):
        self.cmd_id = cmd_id  # 2 bytes
        self.reserve = reserve  # 8 bytes

    def to_bytes(self):
        return struct.pack('!H8s', self.cmd_id, self.reserve)

# Calculate CRC16 checksum with two bytes
def calculate_crc_two_bytes(data):
    check_sum = 0
    should_checksum_len = len(data) - 2

    # Print the original data in hexadecimal format
    print("Original Data:", ' '.join(f'{byte:02X}' for byte in data))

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
    print(f"Calculated Checksum: {check_sum:04X}")

    return check_sum

def send_upgrade_status_query(cmd_id=COMMAND_CODE, reserve_data=None, verbose=True):
    """
    Send upgrade status query message via UDP.

    Args:
        cmd_id (int): Command ID (default: 0x340E)
        reserve_data (bytes): Reserved data (default: 8 bytes of null)
        verbose (bool): Print debug information (default: True)

    Returns:
        bool: True if message sent successfully, False otherwise
    """
    try:
        # Use default reserve data if not provided
        if reserve_data is None:
            reserve_data = b'\x00' * 8  # 8 bytes of reserved null bytes

        # Create an instance of the structure
        packet = StartPacketUpdateReq(cmd_id=cmd_id, reserve=reserve_data)
        data_payload = packet.to_bytes()


        # Define the message header to be sent
        data_len = len(data_payload) - 1  # Calculate data length in real-time
        header = struct.pack('!H', 0xEB90)  # Identifier
        header += struct.pack('!H', (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
        header += struct.pack('!H', (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT)
        header += struct.pack('!H', data_len)

        if verbose:
            print(f"Header length (in bytes): {len(header)}")

        # Define the message to be sent
        message = header + data_payload
        crc = calculate_crc_two_bytes(message)
        if verbose:
            print(f"Calculated CRC: {crc}")
        message += struct.pack('!H', crc)
        if verbose:
            print(f"CRC position (in bytes): {len(message) - 2}-{len(message) - 1}")

        # Send the message
        udp_socket, target_address = open_udp(LOCAL_IPV4_ADDRESS, UDP_PORT)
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
