#!/usr/bin/env python3

import struct
import time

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
COMMAND_CODE = 0x0002  # Command code

# Define a structure for the data payload with added padding
class DataPayload:
    def __init__(self, command_code, time_seconds, time_subseconds, validity,
                 quaternion_q0, quaternion_q1, quaternion_q2, quaternion_q3,
                 angular_velocity_wx, angular_velocity_wy, angular_velocity_wz, padding=0xAA):
        self.command_code = command_code  # 2 bytes
        self.time_seconds = time_seconds  # 4 bytes
        self.time_subseconds = time_subseconds  # 2 bytes
        self.validity = validity  # 1 byte
        self.quaternion_q0 = quaternion_q0  # 4 bytes
        self.quaternion_q1 = quaternion_q1  # 4 bytes
        self.quaternion_q2 = quaternion_q2  # 4 bytes
        self.quaternion_q3 = quaternion_q3  # 4 bytes
        self.angular_velocity_wx = angular_velocity_wx  # 4 bytes (IEEE 754 float)
        self.angular_velocity_wy = angular_velocity_wy  # 4 bytes (IEEE 754 float)
        self.angular_velocity_wz = angular_velocity_wz  # 4 bytes (IEEE 754 float)
        self.padding = padding  # 1 byte padding

    def to_bytes(self):
        # Pack the payload with the padding byte at the end
        return struct.pack('!H I H B I I I I f f f B',
                           self.command_code,
                           self.time_seconds,
                           self.time_subseconds,
                           self.validity,
                           self.quaternion_q0,
                           self.quaternion_q1,
                           self.quaternion_q2,
                           self.quaternion_q3,
                           self.angular_velocity_wx,
                           self.angular_velocity_wy,
                           self.angular_velocity_wz,
                           self.padding)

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

def create_message(payload):
    """Create message to be sent / 创建要发送的消息"""
    DATA_PAYLOAD = payload.to_bytes()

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

def send_satellite_quaternion(command_code=COMMAND_CODE, time_subseconds=0x1234, validity=0x55,
                             quaternion_q0=0x00000001, quaternion_q1=0x00000000,
                             quaternion_q2=0x00000000, quaternion_q3=0x00000000,
                             angular_velocity_wx=0.01, angular_velocity_wy=-0.02,
                             angular_velocity_wz=0.03, padding=0xAA,
                             continuous_send=False, interval=1):
    """
    Send satellite quaternion attitude data / 发送卫星四元数姿态数据

    Args:
        command_code: Command code / 命令代码
        time_subseconds: Time subseconds / 时间子秒
        validity: Validity flag (0x55 indicates valid) / 有效性标识 (0x55表示有效)
        quaternion_q0, quaternion_q1, quaternion_q2, quaternion_q3: Quaternion components / 四元数分量
        angular_velocity_wx, angular_velocity_wy, angular_velocity_wz: Angular velocity components (rad/s) / 角速度分量 (rad/s)
        padding: Padding byte / 填充字节
        continuous_send: Whether to send continuously / 是否连续发送
        interval: Send interval in seconds / 发送间隔 (秒)
    """
    udp_socket, target_address = open_udp(LOCAL_IPV4_ADDRESS, UDP_PORT)

    try:
        if continuous_send:
            while True:
                # Create payload with current timestamp
                payload = DataPayload(
                    command_code=command_code,
                    time_seconds=int(time.time() - time.mktime(time.strptime('2006-01-01 00:00:00', '%Y-%m-%d %H:%M:%S'))),
                    time_subseconds=time_subseconds,
                    validity=validity,
                    quaternion_q0=quaternion_q0,
                    quaternion_q1=quaternion_q1,
                    quaternion_q2=quaternion_q2,
                    quaternion_q3=quaternion_q3,
                    angular_velocity_wx=angular_velocity_wx,
                    angular_velocity_wy=angular_velocity_wy,
                    angular_velocity_wz=angular_velocity_wz,
                    padding=padding
                )

                message = create_message(payload)
                udp_socket.sendto(message, target_address)
                print(f"Sent quaternion message to {target_address[0]}:{target_address[1]}")
                time.sleep(interval)
        else:
            # Single send
            payload = DataPayload(
                command_code=command_code,
                time_seconds=int(time.time() - time.mktime(time.strptime('2006-01-01 00:00:00', '%Y-%m-%d %H:%M:%S'))),
                time_subseconds=time_subseconds,
                validity=validity,
                quaternion_q0=quaternion_q0,
                quaternion_q1=quaternion_q1,
                quaternion_q2=quaternion_q2,
                quaternion_q3=quaternion_q3,
                angular_velocity_wx=angular_velocity_wx,
                angular_velocity_wy=angular_velocity_wy,
                angular_velocity_wz=angular_velocity_wz,
                padding=padding
            )

            message = create_message(payload)
            udp_socket.sendto(message, target_address)
            print(f"Sent quaternion message to {target_address[0]}:{target_address[1]}")

    except KeyboardInterrupt:
        print("Stopped sending messages.")
    finally:
        udp_socket.close()

def main():
    """Main function: send quaternion attitude data with default parameters / 主函数：使用默认参数发送四元数姿态数据"""
    print("Starting satellite quaternion transmission with default parameters...")
    print("Quaternion: Q0=0x00000001, Q1=0x00000000, Q2=0x00000000, Q3=0x00000000")
    print("Angular Velocity: Wx=0.01, Wy=-0.02, Wz=0.03 (rad/s)")

    # Send quaternion data with default parameters
    send_satellite_quaternion()

if __name__ == "__main__":
    main()
