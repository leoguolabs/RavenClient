#!/usr/bin/env python3

import struct
import time

if __package__:
    from .runtime_settings import desktop, open_udp
else:
    from runtime_settings import desktop, open_udp

# Define constants based on C code analysis
UDP_PORT = 3001  # REMOTE_MEAS_LOCAL_PORT from C code
LOCAL_IP_ADDRESS = '172.77.245.111'  # REMOTE_MEAS_IP_ADDR from C code

# Message header constants from C code
# Note: C code expects bytes in order: 0x90, 0xEB, 0x90, 0xEB for header check
UART_FRAME_HEAD_BYTES = b'\x90\xEB\x90\xEB'  # Raw bytes as expected by C code
UART_FRAME_TAIL = 0x1ACF1ACF  # From C code: UART_FRAME_TAIL
M3_RE_TRANSFER_CAN_MSG = 0x3CC1  # From C code: M3_RE_TRANSFER_CAN_MSG

# CAN command constants
CAN_TIME_OF_DATE_BROADCAST = 0x0000  # From C code: #define CAN_TIME_OF_DATE_BROADCAST (0x0)

# Address constants from C code
SCT_M3_COMM = 0x1
LOCAL_D2000_COMM = 0x4000
NO_NEED_ACK = 1

class TodBroadcastPayload:
    def __init__(self, cmd_id, integer_seconds, decimal_seconds):
        self.cmd_id = cmd_id  # 2 bytes - command ID
        self.integer_seconds = integer_seconds  # 4 bytes - integer seconds since 2006-01-01 00:00:00 UTC
        self.decimal_seconds = decimal_seconds  # 4 bytes - microseconds part [0, 999999]

    def to_bytes(self):
        # Pack as network byte order (big endian) - C code uses ntohl() to convert back
        return struct.pack('!H I I',
                          self.cmd_id,           # Network byte order for cmdId
                          self.integer_seconds,  # Network byte order for integer_seconds
                          self.decimal_seconds)  # Network byte order for decimal_seconds

class UartMsgHeader:
    def __init__(self, msg_len, msg_type, src_id, dst_id, if_shield_ack):
        self.head_bytes = UART_FRAME_HEAD_BYTES  # 4 bytes as raw bytes
        self.msg_len = msg_len                   # 2 bytes
        self.msg_type = msg_type                 # 2 bytes
        self.src_id = src_id                     # 2 bytes
        self.dst_id = dst_id                     # 2 bytes
        self.if_shield_ack = if_shield_ack       # 1 byte
        self.reserve = b'\x00\x00\x00'          # 3 bytes reserve

    def to_bytes(self):
        # Use network byte order for all multi-byte fields except head which is raw bytes
        return (self.head_bytes +
                struct.pack('!H H H H B',
                           self.msg_len,
                           self.msg_type,
                           self.src_id,
                           self.dst_id,
                           self.if_shield_ack) +
                self.reserve)

class CanHeader:
    def __init__(self, can_id=0, can_dlc=0):
        self.can_id = can_id    # 4 bytes
        self.can_dlc = can_dlc  # 1 byte - data length
        self.pad = 0            # 1 byte padding
        self.res0 = 0           # 1 byte reserved
        self.res1 = 0           # 1 byte reserved

    def to_bytes(self):
        # Pack CAN header with network byte order for multi-byte fields
        return struct.pack('!I B B B B',
                          self.can_id,    # Network byte order for can_id
                          self.can_dlc,   # Single byte
                          self.pad,       # Single byte
                          self.res0,      # Single byte
                          self.res1)      # Single byte

def calculate_single_byte_crc(data):
    """
    Calculate single byte CRC as used in C code: simple sum of all bytes
    Based on C function: Oam_RemoMeasCrc
    """
    checksum = 0
    for byte in data:
        checksum = (checksum + byte) & 0xFF  # Keep it as single byte
    return checksum

def create_tod_message(cmd_id=CAN_TIME_OF_DATE_BROADCAST, integer_seconds=None, decimal_seconds=None):
    """Create TOD broadcast message matching C code expected format.

    Args:
        cmd_id: Command ID.
        integer_seconds: Integer seconds. If None, current time is used.
        decimal_seconds: Microseconds part in range [0, 999999]. If None and
            integer_seconds is None, current time's microseconds are used. If
            None and integer_seconds is provided, defaults to 0.
    """

    # Derive time components
    if integer_seconds is None and decimal_seconds is None:
        now = time.time()
        integer_seconds = int(now)
        # Ensure strictly within [0, 999999]
        decimal_seconds = int((now - integer_seconds) * 1_000_000)
        if decimal_seconds >= 1_000_000:
            integer_seconds += 1
            decimal_seconds = 0
    elif integer_seconds is None:
        # Only decimal provided; align to current second
        now = time.time()
        integer_seconds = int(now)
    elif decimal_seconds is None:
        # Preserve previous behavior when caller supplied integer only
        decimal_seconds = 0

    # Normalize ranges: carry overflow/underflow into integer part
    if decimal_seconds < 0:
        decimal_seconds = 0
    if decimal_seconds >= 1_000_000:
        carry = decimal_seconds // 1_000_000
        integer_seconds += carry
        decimal_seconds = decimal_seconds % 1_000_000

    # Create TOD payload
    tod_payload = TodBroadcastPayload(cmd_id, integer_seconds, decimal_seconds)
    tod_data = tod_payload.to_bytes()

    # Create CAN header
    can_header = CanHeader(can_id=0, can_dlc=len(tod_data))
    can_data = can_header.to_bytes()

    # Calculate total message length (header + can + tod + 1 byte crc + 4 byte tail)
    total_data_len = len(can_data) + len(tod_data)
    total_msg_len = 16 + total_data_len + 1 + 4  # 16 = uart header size

    # Create UART message header
    uart_header = UartMsgHeader(
        msg_len=total_msg_len,
        msg_type=M3_RE_TRANSFER_CAN_MSG,
        src_id=SCT_M3_COMM,
        dst_id=LOCAL_D2000_COMM,
        if_shield_ack=NO_NEED_ACK
    )
    uart_data = uart_header.to_bytes()

    # Combine header + CAN + TOD data
    message_without_crc_tail = uart_data + can_data + tod_data

    # Calculate CRC (single byte sum of all data)
    crc = calculate_single_byte_crc(message_without_crc_tail)

    # Add CRC and tail
    message = message_without_crc_tail + struct.pack('!B', crc) + struct.pack('!I', UART_FRAME_TAIL)

    return message, integer_seconds, decimal_seconds

def send_tod_broadcast(cmd_id=CAN_TIME_OF_DATE_BROADCAST, integer_seconds=None, decimal_seconds=0, continuous_send=True, interval=1):
    """
    Send TOD time broadcast message / 发送TOD时间广播消息

    Args:
        cmd_id: Command ID (default: CAN_TIME_OF_DATE_BROADCAST) / 命令ID (默认为CAN_TIME_OF_DATE_BROADCAST)
        integer_seconds: Integer seconds (calculated from Unix epoch 1970-01-01 00:00:00 UTC). In single-send mode,
            current time is used if None; in continuous mode, current time is captured once as the start value if None
            and subsequent packets auto-increment by interval. / 整数秒 (从Unix epoch 1970-01-01 00:00:00 UTC开始计算)。
            单次发送时如果为None则实时使用当前时间；连续发送时如果为None则只在启动时取一次当前时间，之后按interval自增。
        decimal_seconds: Decimal seconds (represents whole microseconds in LX10) / 小数秒 (LX10中表示整微秒数)
        continuous_send: Whether to send continuously / 是否连续发送
        interval: Send interval in seconds / 发送间隔 (秒)

    Note:
        - All multi-byte data uses network byte order (big-endian) / 所有多字节数据使用网络字节序(大端序)发送
        - C code uses ntohl() and ntohs() functions to convert network byte order to host byte order / C代码使用ntohl()和ntohs()函数将网络字节序转换为主机字节序
        - UART frame header uses raw byte sequence to match C code byte checking / UART帧头使用原始字节序列以匹配C代码的字节检查
    """

    udp_socket, target_address = open_udp(LOCAL_IP_ADDRESS, UDP_PORT, channel="M3")

    try:
        if continuous_send:
            print(f"Starting continuous TOD broadcast to {target_address[0]}:{target_address[1]}")
            print(f"Send interval: {interval} seconds")
            start_integer_seconds = integer_seconds
            start_decimal_seconds = decimal_seconds
            if start_integer_seconds is None:
                start_integer_seconds = int(time.time())
            if start_decimal_seconds is None:
                start_decimal_seconds = 0
            current_integer_seconds = start_integer_seconds
            increment_seconds = int(interval)
            if increment_seconds <= 0:
                increment_seconds = 1
            print(
                "Starting timestamp: "
                f"integer_seconds={start_integer_seconds}, "
                f"decimal_seconds={start_decimal_seconds}; "
                f"auto-incrementing by {increment_seconds}s"
            )
            print("Press Ctrl+C to stop")

            while True:
                message, int_sec, dec_sec = create_tod_message(cmd_id, current_integer_seconds, start_decimal_seconds)
                udp_socket.sendto(message, target_address)

                print(f"Sent TOD broadcast: integer_seconds={int_sec}, decimal_seconds={dec_sec} (message length: {len(message)} bytes)")

                current_integer_seconds += increment_seconds
                time.sleep(interval)
        else:
            # Single send
            message, int_sec, dec_sec = create_tod_message(cmd_id, integer_seconds, decimal_seconds)
            udp_socket.sendto(message, target_address)

            print(f"Sent TOD broadcast: integer_seconds={int_sec}, decimal_seconds={dec_sec} (message length: {len(message)} bytes)")
            print(f"Message sent to {target_address[0]}:{target_address[1]}")

    except KeyboardInterrupt:
        print("\nStopped sending TOD messages.")
    except Exception as e:
        if desktop():
            raise
        print(f"Error sending message: {e}")
    finally:
        udp_socket.close()

def print_message_details(message):
    """Print detailed message format for debugging / 打印消息的详细格式用于调试"""
    print("Message bytes (hex):", ' '.join(f'{byte:02X}' for byte in message))
    print(f"Message length: {len(message)} bytes")

    # Parse and display message structure
    uart_header = message[:16]
    print("UART Header (16 bytes):", ' '.join(f'{byte:02X}' for byte in uart_header))

    can_header = message[16:24]
    print("CAN Header (8 bytes):", ' '.join(f'{byte:02X}' for byte in can_header))

    tod_data = message[24:-5]
    print("TOD Data:", ' '.join(f'{byte:02X}' for byte in tod_data))

    crc_byte = message[-5]
    print(f"CRC (1 byte): {crc_byte:02X}")

    tail = message[-4:]
    print("Tail (4 bytes):", ' '.join(f'{byte:02X}' for byte in tail))

def main():
    """Main function: send TOD broadcast with default parameters / 主函数：使用默认参数发送TOD广播"""
    print("Starting TOD (Time of Date) broadcast transmission...")
    print("Message format matches C code expectations:")
    print("- UART Header (16 bytes) - Uses network byte order for multi-byte fields")
    print("- CAN Header (8 bytes) - Uses network byte order for multi-byte fields")
    print("- TOD Data (10 bytes) - Uses network byte order (C code expects ntohl/ntohs)")
    print("- CRC (1 byte) - Single byte checksum")
    print("- Tail (4 bytes) - Network byte order")
    print()
    print("Network byte order (big-endian) is used for all multi-byte data")
    print("to match C code expectations (ntohl/ntohs conversion)")
    print()

    # Show a sample message format
    message, int_sec, dec_sec = create_tod_message()
    print("Sample message details:")
    print_message_details(message)
    print()

    # Start sending
    send_tod_broadcast()

if __name__ == "__main__":
    main()
