#!/usr/bin/env python3

import struct
import time

if __package__:
    from .runtime_settings import desktop, open_udp
else:
    from runtime_settings import desktop, open_udp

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
COMMAND_CODE = 0x340A  # Example command code

# Define a structure for the startPacketUpdateReq
class StartPacketUpdateReq:
    def __init__(self, cmd_id, version, reserve):
        self.cmd_id = cmd_id  # 2 bytes
        self.version = version  # 32 bytes
        self.reserve = reserve  # 8 bytes

    def to_bytes(self):
        return struct.pack('!H32s8s', self.cmd_id, self.version, self.reserve)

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

def create_message(packet):
    """Create message to be sent / 创建要发送的消息"""
    DATA_PAYLOAD = packet.to_bytes()

    # Define the message header to be sent
    data_len = len(DATA_PAYLOAD) - 1  # Calculate data length in real-time
    header = struct.pack('!H', 0xEB90)  # Identifier
    header += struct.pack('!H', (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
    header += struct.pack('!H', (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT)
    header += struct.pack('!H', data_len)

    print(f"Header length (in bytes): {len(header)}")

    # Define the message to be sent
    message = header + DATA_PAYLOAD
    crc = calculate_crc_two_bytes(message)
    print(f"Calculated CRC: {crc}")
    message += struct.pack('!H', crc)
    print(f"CRC position (in bytes): {len(message) - 2}-{len(message) - 1}")

    return message

def send_start_upgrade(cmd_id=COMMAND_CODE, version=b'version_1.0_example_data',  reserve=b'\x00' * 8):
    """
    Send start upgrade package request / 发送启动升级包请求

    Args:
        cmd_id: Command ID / 命令ID
        version: Version information (max 32 bytes) / 版本信息 (最大32字节)
        reserve: Reserved field (8 bytes) / 保留字段 (8字节)
    """
    # Ensure version field is 32 bytes, pad with null bytes if insufficient, truncate if exceeding
    if isinstance(version, str):
        version = version.encode('utf-8')
    version_data = version[:32].ljust(32, b'\x00')

    # Ensure reserve field is 8 bytes
    if len(reserve) < 8:
        reserve_data = reserve.ljust(8, b'\x00')
    else:
        reserve_data = reserve[:8]

    # Create upgrade package request instance
    packet = StartPacketUpdateReq(cmd_id=cmd_id, version=version_data, reserve=reserve_data)

    udp_socket, target_address = open_udp(LOCAL_IPV4_ADDRESS, UDP_PORT)

    try:
        message = create_message(packet)
        udp_socket.sendto(message, target_address)
        print(f"Sent start upgrade message to {target_address[0]}:{target_address[1]}")
    except Exception as e:
        if desktop():
            raise
        print(f"Error sending message: {e}")
    finally:
        udp_socket.close()

def main():
    """Main function: send start upgrade request with default parameters / 主函数：使用默认参数发送启动升级请求"""
    print("Starting upgrade packet transmission with default parameters...")
    print("Version: version_1.0_example_data")
    print("Reserve: 8 bytes of null data")

    # Send start upgrade request with default parameters
    send_start_upgrade()

if __name__ == "__main__":
    main()
