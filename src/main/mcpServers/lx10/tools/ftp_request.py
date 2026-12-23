#!/usr/bin/env python3

import struct
import time

if __package__:
    from . import smu_reply
    from .runtime_settings import desktop, open_udp
else:
    import smu_reply
    from runtime_settings import desktop, open_udp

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
FTP_COMMAND_CODE = 0x1D1  # FTP请求命令码

# File type constants
FILE_TYPE_FIRMWARE = 0xFF          # 重构包
FILE_TYPE_LINGXI_TEST_CONFIG = 0xC1    # 灵犀卫星测试计划配置文件
FILE_TYPE_LINGXI_REMOTE_DATA = 0xC2    # 灵犀卫星遥感数据文件
FILE_TYPE_LINGXI_HISTORY_TELEMETRY = 0xC3  # 灵犀卫星历史遥测数据

# Operation type constants
OPER_TYPE_READ = 0x00   # 读取
OPER_TYPE_WRITE = 0x11  # 写入

# Define a structure for the ftpReqData_with_padding
class FtpReqData:
    def __init__(self, cmd_id, file_type, sub_file_type, file_size, oper_type, file_full_path, padding=0xAA):
        self.cmd_id = cmd_id              # 2 bytes - command code
        self.file_type = file_type        # 1 byte - receive file type
        self.sub_file_type = sub_file_type # 1 byte - sub file type
        self.file_size = file_size        # 4 bytes - file size
        self.oper_type = oper_type        # 1 byte - operation type
        self.file_full_path = file_full_path  # 128 bytes - full file path
        self.padding = padding            # 1 byte - padding byte

    def to_bytes(self):
        # Ensure file_full_path is 128 bytes, pad with null bytes if insufficient, truncate if exceeding
        if isinstance(self.file_full_path, str):
            path_bytes = self.file_full_path.encode('utf-8')
        else:
            path_bytes = self.file_full_path

        path_data = path_bytes[:128].ljust(128, b'\x00')

        return struct.pack('!H2B1I1B128s1B',
                          self.cmd_id,
                          self.file_type,
                          self.sub_file_type,
                          self.file_size,
                          self.oper_type,
                          path_data,
                          self.padding)

# Calculate CRC16 checksum with two bytes (same as upgrade.py)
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

def send_ftp_request(file_type=FILE_TYPE_FIRMWARE,
                    sub_file_type=0x00,
                    file_size=0,
                    oper_type=OPER_TYPE_READ,
                    file_full_path="/example/file/path.bin",
                    cmd_id=FTP_COMMAND_CODE, *, reply_timeout=0):
    """
    Send FTP file transfer request / 发送FTP文件传输请求

    Args:
        file_type: File type (0xFF=firmware, 0xC1=LingXi test config, 0xC2=LingXi remote data, 0xC3=LingXi history telemetry) / 文件类型 (0xFF=重构包, 0xC1=灵犀卫星测试计划配置文件, 0xC2=灵犀卫星遥感数据文件, 0xC3=灵犀卫星历史遥测数据)
        sub_file_type: Sub file type / 子文件类型
        file_size: File size / 文件大小
        oper_type: Operation type (0x00=read, 0x11=write) / 操作类型 (0x00=读取, 0x11=写入)
        file_full_path: Full file path (max 128 bytes) / 文件全路径 (最大128字节)
        cmd_id: Command ID / 命令ID
    """

    # Create FTP request instance
    packet = FtpReqData(
        cmd_id=cmd_id,
        file_type=file_type,
        sub_file_type=sub_file_type,
        file_size=file_size,
        oper_type=oper_type,
        file_full_path=file_full_path
    )

    message = create_message(packet)
    if reply_timeout:
        return smu_reply.exchange(message, smu_reply.FTP_NOTIFICATION_REPLY, reply_timeout)

    udp_socket, target_address = open_udp(UDP_PORT)
    try:
        udp_socket.sendto(message, target_address)
        print(f"Sent FTP request message to {target_address[0]}:{target_address[1]}")
        print(f"File Type: {file_type:02X}, Operation: {oper_type:02X}")
        print(f"File Path: {file_full_path}")
        print(f"File Size: {file_size} bytes")
    except Exception as e:
        if desktop():
            raise
        print(f"Error sending message: {e}")
    finally:
        udp_socket.close()

def send_firmware_download_request(file_path="/firmware/update.bin", file_size=1024000, *, reply_timeout=0):
    """Send firmware package download request / 发送重构包下载请求"""
    print("Sending firmware package download request...")
    return send_ftp_request(
        reply_timeout=reply_timeout,
        file_type=FILE_TYPE_FIRMWARE,
        sub_file_type=0x00,
        file_size=file_size,
        oper_type=OPER_TYPE_READ,
        file_full_path=file_path
    )

def send_lingxi_test_config_request(file_path="/config/lingxi_test_plan.conf", file_size=2048):
    """Send LingXi satellite test plan config file request / 发送灵犀卫星测试计划配置文件请求"""
    print("Sending LingXi satellite test plan config file request...")
    send_ftp_request(
        file_type=FILE_TYPE_LINGXI_TEST_CONFIG,
        sub_file_type=0x00,
        file_size=file_size,
        oper_type=OPER_TYPE_READ,
        file_full_path=file_path
    )

def send_lingxi_remote_data_request(file_path="/data/lingxi_remote_sensing.dat", file_size=512000):
    """Send LingXi satellite remote sensing data file request / 发送灵犀卫星遥感数据文件请求"""
    print("Sending LingXi satellite remote sensing data request...")
    send_ftp_request(
        file_type=FILE_TYPE_LINGXI_REMOTE_DATA,
        sub_file_type=0x00,
        file_size=file_size,
        oper_type=OPER_TYPE_READ,
        file_full_path=file_path
    )

def send_lingxi_history_telemetry_request(file_path="/telemetry/telemetry_info.txt", file_size=256000):
    """Send LingXi satellite history telemetry data request / 发送灵犀卫星历史遥测数据请求"""
    print("Sending LingXi satellite history telemetry data request...")
    send_ftp_request(
        file_type=FILE_TYPE_LINGXI_HISTORY_TELEMETRY,
        sub_file_type=0x00,
        file_size=file_size,
        oper_type=OPER_TYPE_READ,
        file_full_path=file_path
    )

def main():
    """Main function: demonstrate different types of FTP requests / 主函数：演示不同类型的FTP请求"""
    print("=== FTP Request Tool ===")
    print("1. Firmware package download request (0xFF)")
    print("2. LingXi satellite test plan config file request (0xC1)")
    print("3. LingXi satellite remote sensing data request (0xC2)")
    print("4. LingXi satellite history telemetry data request (0xC3)")
    print("5. Custom request")

    choice = input("Please select request type (1-5, or press Enter for default): ").strip()

    if choice == "1":
        send_firmware_download_request()
    elif choice == "2":
        send_lingxi_test_config_request()
    elif choice == "3":
        send_lingxi_remote_data_request()
    elif choice == "4":
        send_lingxi_history_telemetry_request()
    elif choice == "5":
        # Custom request
        file_type = int(input("File type (0xFF, 0xC1, 0xC2, 0xC3): "), 16)
        sub_file_type = int(input("Sub file type: "))
        file_size = int(input("File size: "))
        oper_type = int(input("Operation type (0x00=read, 0x11=write): "), 16)
        file_path = input("File path: ")

        send_ftp_request(file_type, sub_file_type, file_size, oper_type, file_path)
    else:
        # Default: send firmware download request
        print("Using default: firmware package download request")
        send_firmware_download_request()

if __name__ == "__main__":
    main()
