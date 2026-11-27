#!/usr/bin/env python3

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
COMMAND_CODE = 0x0a00  # GNSS Navigation Parameter command code

# Define a structure for the GNSS navigation parameter payload based on gnssNavigationParam_t
class NavigationDataPayload:
    def __init__(self, cmd_id, toc, af0, af1, af2,
                 alpha0, alpha1, alpha2, alpha3,
                 beta0, beta1, beta2, beta3):
        self.cmd_id = cmd_id
        self.toc = toc
        self.af0 = af0
        self.af1 = af1
        self.af2 = af2
        self.alpha0 = alpha0
        self.alpha1 = alpha1
        self.alpha2 = alpha2
        self.alpha3 = alpha3
        self.beta0 = beta0
        self.beta1 = beta1
        self.beta2 = beta2
        self.beta3 = beta3

    def to_bytes(self):
        # Pack the data according to gnssNavigationParam_t structure
        # uint16_t commandCode, int32_t toc, int32_t af0, int32_t af1, int16_t af2,
        # uint8_t alpha0-3, uint8_t beta0-3
        return struct.pack('!H i i i h B B B B B B B B',
                          self.cmd_id,      # uint16_t commandCode
                          self.toc,         # int32_t toc
                          self.af0,         # int32_t af0
                          self.af1,         # int32_t af1
                          self.af2,         # int16_t af2
                          self.alpha0,      # uint8_t alpha0
                          self.alpha1,      # uint8_t alpha1
                          self.alpha2,      # uint8_t alpha2
                          self.alpha3,      # uint8_t alpha3
                          self.beta0,       # uint8_t beta0
                          self.beta1,       # uint8_t beta1
                          self.beta2,       # uint8_t beta2
                          self.beta3)       # uint8_t beta3

# Calculate CRC16 checksum with two bytes (reuse from ephemeris.py)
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

def send_gnss_navigation_parameters(cmd_id=COMMAND_CODE,
                                  toc=1234567890, af0=123456, af1=789, af2=12,
                                  alpha0=0x12, alpha1=0x34, alpha2=0x56, alpha3=0x78,
                                  beta0=0x9A, beta1=0xBC, beta2=0xDE, beta3=0xF0,
                                  continuous_send=False, interval=1):
    """
    Send GNSS navigation parameters / 发送GNSS导航电文参数

    Args:
        cmd_id: Command code (0x0a00) / 命令码 (0x0a00)
        toc: Reference time of clock data (seconds) / 参考时刻，单位：秒
        af0: Clock bias (seconds) / 钟差零阶项，单位：秒
        af1: Clock drift (seconds/second) / 钟差一阶项，单位：秒/秒
        af2: Clock drift rate (seconds/second²) / 钟差二阶项，单位：秒/秒²
        alpha0-alpha3: Ionospheric model alpha parameters / 电离层模型α参数
        beta0-beta3: Ionospheric model beta parameters / 电离层模型β参数
        continuous_send: Whether to send continuously / 是否连续发送
        interval: Send interval in seconds / 连续发送的间隔 (秒)
    """
    # Create navigation data payload instance
    payload = NavigationDataPayload(
        cmd_id=cmd_id,
        toc=toc,
        af0=af0,
        af1=af1,
        af2=af2,
        alpha0=alpha0,
        alpha1=alpha1,
        alpha2=alpha2,
        alpha3=alpha3,
        beta0=beta0,
        beta1=beta1,
        beta2=beta2,
        beta3=beta3
    )

    udp_socket, target_address = open_udp(LOCAL_IPV4_ADDRESS, UDP_PORT)

    try:
        if continuous_send:
            while True:
                message = create_message(payload)
                udp_socket.sendto(message, target_address)
                print(f"Sent GNSS navigation parameters (toc={toc}, af0={af0}, af1={af1}, af2={af2}) to {target_address[0]}:{target_address[1]}")
                print(f"Ionospheric alpha: [{alpha0:02X}, {alpha1:02X}, {alpha2:02X}, {alpha3:02X}]")
                print(f"Ionospheric beta:  [{beta0:02X}, {beta1:02X}, {beta2:02X}, {beta3:02X}]")
                time.sleep(interval)
        else:
            message = create_message(payload)
            udp_socket.sendto(message, target_address)
            print(f"Sent GNSS navigation parameters (toc={toc}, af0={af0}, af1={af1}, af2={af2}) to {target_address[0]}:{target_address[1]}")
            print(f"Ionospheric alpha: [{alpha0:02X}, {alpha1:02X}, {alpha2:02X}, {alpha3:02X}]")
            print(f"Ionospheric beta:  [{beta0:02X}, {beta1:02X}, {beta2:02X}, {beta3:02X}]")
    except KeyboardInterrupt:
        print("Stopped sending messages.")
    finally:
        udp_socket.close()

def send_test_scenarios():
    """Send predefined test scenarios / 发送预定义的测试场景"""

    print("\n=== Test Scenario 1: Normal Navigation Parameters ===")
    print("Normal clock parameters and ionospheric model")
    send_gnss_navigation_parameters(
        toc=1609459200,      # 2021-01-01 00:00:00 UTC timestamp
        af0=123456,          # Clock bias
        af1=789,             # Clock drift
        af2=12,              # Clock drift rate
        alpha0=0x12, alpha1=0x34, alpha2=0x56, alpha3=0x78,  # Ionospheric alpha
        beta0=0x9A, beta1=0xBC, beta2=0xDE, beta3=0xF0       # Ionospheric beta
    )

    time.sleep(2)

    print("\n=== Test Scenario 2: Zero Clock Parameters ===")
    print("Zero clock parameters for testing edge cases")
    send_gnss_navigation_parameters(
        toc=0,               # Zero reference time
        af0=0,               # Zero clock bias
        af1=0,               # Zero clock drift
        af2=0,               # Zero clock drift rate
        alpha0=0x00, alpha1=0x00, alpha2=0x00, alpha3=0x00,  # Zero alpha
        beta0=0x00, beta1=0x00, beta2=0x00, beta3=0x00       # Zero beta
    )

    time.sleep(2)

    print("\n=== Test Scenario 3: Maximum Values ===")
    print("Maximum/boundary values for stress testing")
    send_gnss_navigation_parameters(
        toc=2147483647,      # Maximum int32_t
        af0=-2147483648,     # Minimum int32_t (negative)
        af1=2147483647,      # Maximum int32_t
        af2=-32768,          # Minimum int16_t (negative)
        alpha0=0xFF, alpha1=0xFF, alpha2=0xFF, alpha3=0xFF,  # Maximum uint8_t
        beta0=0xFF, beta1=0xFF, beta2=0xFF, beta3=0xFF       # Maximum uint8_t
    )

def test_message_creation():
    """Test message creation without sending / 测试消息创建但不发送"""
    print("Testing message creation for GNSS navigation parameters...")

    # Create test payload
    payload = NavigationDataPayload(
        cmd_id=COMMAND_CODE,
        toc=1609459200,
        af0=123456,
        af1=789,
        af2=12,
        alpha0=0x12, alpha1=0x34, alpha2=0x56, alpha3=0x78,
        beta0=0x9A, beta1=0xBC, beta2=0xDE, beta3=0xF0
    )

    # Create message
    message = create_message(payload)

    print(f"Message created successfully!")
    print(f"Total message length: {len(message)} bytes")
    print(f"Message hex: {message.hex().upper()}")

    # Verify payload structure
    payload_bytes = payload.to_bytes()
    print(f"Payload length: {len(payload_bytes)} bytes")
    print(f"Payload structure verification:")
    print(f"  Command Code: 0x{payload.cmd_id:04X}")
    print(f"  TOC: {payload.toc}")
    print(f"  Clock parameters: af0={payload.af0}, af1={payload.af1}, af2={payload.af2}")
    print(f"  Alpha: [{payload.alpha0:02X}, {payload.alpha1:02X}, {payload.alpha2:02X}, {payload.alpha3:02X}]")
    print(f"  Beta:  [{payload.beta0:02X}, {payload.beta1:02X}, {payload.beta2:02X}, {payload.beta3:02X}]")

def main():
    """Main function: send GNSS navigation parameters with default parameters / 主函数：使用默认参数发送GNSS导航电文参数"""
    print("Starting GNSS navigation parameter transmission...")
    print("Command Code: 0x0A00 (GNSS Navigation Parameters)")
    print("Clock Parameters: Reference Time (toc), Clock Bias (af0), Clock Drift (af1), Clock Drift Rate (af2)")
    print("Ionospheric Model: Alpha parameters (α0-α3) and Beta parameters (β0-β3)")
    print()

    # Test message creation first
    print("1. Testing message creation...")
    test_message_creation()
    print("\n" + "="*60)

    # Ask user what to do
    print("Choose an option:")
    print("1. Send single navigation message")
    print("2. Run predefined test scenarios")
    print("3. Exit")
    print("Enter your choice (1-3): ", end="")

    try:
        choice = input().strip()
        if choice == '1':
            send_gnss_navigation_parameters()
        elif choice == '2':
            send_test_scenarios()
        elif choice == '3':
            print("Exiting...")
        else:
            print("Invalid choice. Exiting...")
    except KeyboardInterrupt:
        print("\nProgram interrupted.")

if __name__ == "__main__":
    main()
