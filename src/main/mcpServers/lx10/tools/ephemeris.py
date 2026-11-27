#!/usr/bin/env python3

# Excel文件中的数据实例
## 轨道六根数（开普勒轨道参数） 页签：ECI_六根数
# | TIME (YYYY:MM:DD) | Semi-major Axis (km) | Eccentricity | Inclination (rad) | RAAN (rad) | Arg of Perigee (rad) | True Anomaly (rad) |
# | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
# | 2025:05:02:14:00:00.000 | 6878.137 | 0 | 1.699541 | 3.454543 | 0 | 5.863981 |
# | 2025:05:02:14:00:00.020 | 6878.137 | 0 | 1.699541 | 3.454543 | 0 | 5.864003 |
# | 2025:05:02:14:00:00.040 | 6878.137 | 0 | 1.699541 | 3.454543 | 0 | 5.864025 |

## 位置与速度（笛卡尔坐标） 页签：ECEF_R
# | Time (YYYY:MM:DD) | x (km) | y (km) | z (km) | Derivative x (km/sec) | Derivative y (km/sec) | Derivative z (km/sec) |
# | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
# | 2025:05:02:14:00:00.000 | 4108.3757 | 4758.15846 | -2791.061 | -0.839006 | 3.316041 | 6.888125 |
# | 2025:05:02:14:00:00.020 | 4108.3925 | 4758.21669 | -2790.9234 | -0.838897 | 3.315928 | 6.888194 |
# | 2025:05:02:14:00:00.040 | 4108.4093 | 4758.28291 | -2790.7859 | -0.838787 | 3.315814 | 6.888262 |


import struct
import time

if __package__:
    from .runtime_settings import open_udp
else:
    from runtime_settings import open_udp

# Define constants
UDP_PORT = 10030
LOCAL_IPV4_ADDRESS = '172.77.245.111'  # Adjust this IP address to your environment.
INTERFACE_INDEX = 0  # You may need to set this value depending on your system configuration
MESSAGE_HEADER = b'\xeb\x90'
VERSION = 0b000  # 3 bits
TYPE = 0b1  # 1 bit
SECONDARY_HEADER_FLAG = 0b0  # 1 bit
APID = 0b00110000011  # 11 bits
GROUP_FLAG = 0b01  # 2 bits
SOURCE_SEQ_COUNT = 0x0000  # 14 bits
COMMAND_CODE = 0x0001  # Command code

# Define a structure for the data payload based on singleEphemerisFmtReq
class DataPayload:
    def __init__(self, cmd_id, local_or_neighbour, sat_id, cell_id, valid,
                 position_x, position_y, position_z, speed_x, speed_y, speed_z,
                 semi_major_5bytes, eccentricity, perigee_argument,
                 ascending_longitude, inclination, mean_anomaly,
                 time_seconds=None, time_decimal=None):
        self.cmd_id = cmd_id
        self.local_or_neighbour = local_or_neighbour
        self.sat_id = sat_id
        self.cell_id = cell_id
        self.valid = valid
        self.position_x = position_x
        self.position_y = position_y
        self.position_z = position_z
        self.speed_x = speed_x
        self.speed_y = speed_y
        self.speed_z = speed_z
        self.semi_major_5bytes = semi_major_5bytes
        self.eccentricity = eccentricity
        self.perigee_argument = perigee_argument
        self.ascending_longitude = ascending_longitude
        self.inclination = inclination
        self.mean_anomaly = mean_anomaly
        self.time_seconds = time_seconds
        self.time_decimal = time_decimal

    def to_bytes(self):
        # Use provided time parameters or calculate current time if not provided
        if self.time_seconds is not None:
            time_seconds = self.time_seconds
        else:
            time_seconds = int(time.time() + 3 - time.mktime(time.strptime('2006-01-01 00:00:00', '%Y-%m-%d %H:%M:%S')))

        if self.time_decimal is not None:
            time_decimal = self.time_decimal
        else:
            time_decimal = 0x1234  # Example decimal seconds, constant or could be updated

        return struct.pack('!H B H 5s B I H i i i i i i 5s I I I i I',
                           self.cmd_id,
                           self.local_or_neighbour,
                           self.sat_id,
                           self.cell_id,
                           self.valid,
                           time_seconds,
                           time_decimal,
                           self.position_x,
                           self.position_y,
                           self.position_z,
                           self.speed_x,
                           self.speed_y,
                           self.speed_z,
                           self.semi_major_5bytes,
                           self.eccentricity,
                           self.perigee_argument,
                           self.ascending_longitude,
                           self.inclination,
                           self.mean_anomaly)

# Calculate CRC16 checksum
def calculate_crc(data):
    check_sum = 0
    should_checksum_len = len(data) - 2
    for i in range(2, should_checksum_len + 2):
        check_sum += data[i]
    check_sum = ~check_sum & 0xFFFF
    return check_sum

# Calculate CRC16 checksum with two bytes
def calculate_crc_two_bytes(data):
    # Initialize checksum
    check_sum = 0

    # Length of data excluding the last two bytes for checksum
    should_checksum_len = len(data) - 2

    # Print the original data in hexadecimal format
    print("Original Data:", ' '.join(f'{byte:02X}' for byte in data))

    # Process data two bytes at a time
    i = 2  # Start from the third byte
    while i < should_checksum_len + 2:
        if i + 1 < should_checksum_len + 2:
            # Combine two bytes to form a 16-bit word
            word = (data[i] << 8) | data[i + 1]
        else:
            # If only one byte is left, pad with 0xAA as the lower byte
            word = (data[i] << 8) | 0xAA
        check_sum += word
        i += 2

    # Invert the checksum and mask to 16 bits
    check_sum = ~check_sum & 0xFFFF

    # Print the calculated checksum in hexadecimal format
    print(f"Calculated Checksum: {check_sum:04X}")

    return check_sum

# Define the message header to be sent
def create_message(payload):
    # Print the hexadecimal representation of the packed header data
    apid = struct.pack('!H', (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
    print("Packed header data in hexadecimal:", apid.hex().upper())

    DATA_PAYLOAD = payload.to_bytes()
    data_len = len(DATA_PAYLOAD) - 1  # Calculate data length
    header = struct.pack('!H', 0xEB90)  # Identifier
    header += struct.pack('!H', (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
    header += struct.pack('!H', (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT)
    header += struct.pack('!H', data_len)

    # Define the message to be sent
    message = header + DATA_PAYLOAD
    crc = calculate_crc_two_bytes(message)
    message += struct.pack('!H', crc)
    return message

def send_satellite_ephemeris(cmd_id=COMMAND_CODE, local_or_neighbour=0x55, sat_id=1,
                           cell_id=b'\x01\x02\x03\x04\x05', valid=0x55,
                           position_x=-4628788, position_y=2121624, position_z=908050,
                           speed_x=-47015, speed_y=-61615, speed_z=-95924,
                           semi_major_5bytes=b'\x00\x03\x44\xC1\x86', eccentricity=97504,
                           perigee_argument=133902393, ascending_longitude=256429173,
                           inclination=37361370, mean_anomaly=258859089,
                           time_seconds=None, time_decimal=None,
                           continuous_send=False, interval=1):
    """
    Send satellite ephemeris data / 发送卫星星历数据

    Args:
        local_or_neighbour: Local satellite (0x55) or neighbor satellite (0xAA) identifier / 本星(0x55)或邻星(0xAA)标识
        sat_id: Satellite ID / 卫星ID
        cell_id: Cell ID (5 bytes) / 小区ID (5字节)
        valid: Valid flag (0x55:valid, 0xAA:invalid) / 有效标识 (0x55:有效, 0xAA:无效)
        position_x, position_y, position_z: Satellite position coordinates (X, Y, Z), unit: 1.3m / 卫星位置坐标 (X, Y, Z)，量纲为1.3米
        speed_x, speed_y, speed_z: Satellite velocity (X, Y, Z), unit: 0.06m/s / 卫星速度 (X, Y, Z)，量纲为0.06米/秒
        semi_major_5bytes: Semi-major axis (5 bytes), unsigned integer, unit: meters / 半长轴 (5字节)，无符号整型，单位米
        eccentricity: Eccentricity, unsigned integer / 偏心率，无符号整型
        perigee_argument: Perigee argument, unit: rad / 近地点幅角，单位rad
        ascending_longitude: Ascending node longitude, unit: rad / 升交点经度，单位rad
        inclination: Inclination, unit: rad / 倾角，单位rad
        mean_anomaly: Mean anomaly, unit: rad / 平近点角，单位rad
        time_seconds: Time in seconds since 2006-01-01 00:00:00, if None will use current time / 自2006-01-01 00:00:00以来的秒数，如果为None则使用当前时间
        time_decimal: Decimal part of time, if None will use default value 0x1234 / 时间的小数部分，如果为None则使用默认值0x1234
        continuous_send: Whether to send continuously / 是否连续发送
        interval: Send interval in seconds / 连续发送的间隔 (秒)
    """
    # Create data payload instance
    payload = DataPayload(
        cmd_id=cmd_id,
        local_or_neighbour=local_or_neighbour,
        sat_id=sat_id,
        cell_id=cell_id,
        valid=valid,
        position_x=position_x,
        position_y=position_y,
        position_z=position_z,
        speed_x=speed_x,
        speed_y=speed_y,
        speed_z=speed_z,
        semi_major_5bytes=semi_major_5bytes,
        eccentricity=eccentricity,
        perigee_argument=perigee_argument,
        ascending_longitude=ascending_longitude,
        inclination=inclination,
        mean_anomaly=mean_anomaly,
        time_seconds=time_seconds,
        time_decimal=time_decimal
    )

    udp_socket, target_address = open_udp(LOCAL_IPV4_ADDRESS, UDP_PORT)

    try:
        if continuous_send:
            while True:
                message = create_message(payload)
                udp_socket.sendto(message, target_address)
                print(f"Sent satellite {sat_id} ephemeris with time_seconds {int(time.time() - time.mktime(time.strptime('2006-01-01 00:00:00', '%Y-%m-%d %H:%M:%S')))} to {target_address[0]}:{target_address[1]}")
                time.sleep(interval)
        else:
            message = create_message(payload)
            udp_socket.sendto(message, target_address)
            print(f"Sent satellite {sat_id} ephemeris with time_seconds {int(time.time() - time.mktime(time.strptime('2006-01-01 00:00:00', '%Y-%m-%d %H:%M:%S')))} to {target_address[0]}:{target_address[1]}")
    except KeyboardInterrupt:
        print("Stopped sending messages.")
    finally:
        udp_socket.close()

def main():
    """Main function: send ephemeris data with default parameters / 主函数：使用默认参数发送星历数据"""
    print("Starting satellite ephemeris transmission with default parameters...")
    print("Ephemeris Position and Velocity: Position (X:-4628788, Y:2121624, Z:908050), Speed (X:-47015, Y:-61615, Z:-95924)")
    print("Orbital Parameters: Semi-Major Axis, Eccentricity(97504), Perigee Argument(133902393)")
    print("Track Plane Parameters: Ascending Node Longitude(256429173), Inclination(37361370), Mean Anomaly(258859089)")

    # Send ephemeris data with default parameters
    send_satellite_ephemeris()

if __name__ == "__main__":
    main()
