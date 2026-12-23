#!/usr/bin/env python3

import struct
import time
import sys

if __package__:
    from .runtime_settings import open_udp
else:
    from runtime_settings import open_udp

# Constants
UDP_PORT = 10030
INTERFACE_INDEX = 0
COMMAND_CODE = 0x0812
PRIORITY_FIELDS = ("digital_process_log", "remote_sensing_file", "spectrum_noise_file",
                   "history_telemetry", "feedlink_telemetry")

# Header constants
VERSION = 0b000
TYPE = 0b1
SECONDARY_HEADER_FLAG = 0b0
APID = 0b00110000011
GROUP_FLAG = 0b01
SOURCE_SEQ_COUNT = 0x0000

# DataPayload class
class DataPayload:
    def __init__(self, command_code, digitalProcessLog, remoteSensingFile, spectrumNoiseFile, historyTelemetry, feedlinkTelemetry, reserved=0xFF):
        self.command_code = command_code
        self.digitalProcessLog = digitalProcessLog
        self.remoteSensingFile = remoteSensingFile
        self.spectrumNoiseFile = spectrumNoiseFile
        self.historyTelemetry = historyTelemetry
        self.feedlinkTelemetry = feedlinkTelemetry
        self.reserved = reserved

    def to_bytes(self):
        return struct.pack('!H6B',
                           self.command_code,
                           self.digitalProcessLog,
                           self.remoteSensingFile,
                           self.spectrumNoiseFile,
                           self.historyTelemetry,
                           self.feedlinkTelemetry,
                           self.reserved)

# CRC Calculation
def calculate_crc_two_bytes(data):
    check_sum = 0
    should_checksum_len = len(data) - 2
    print("Original Data:", ' '.join(f'{byte:02X}' for byte in data))
    i = 2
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

def send_file_priority_request(digital_process_log=1,
                              remote_sensing_file=2,
                              spectrum_noise_file=3,
                              history_telemetry=4,
                              feedlink_telemetry=5,
                              reserved=0xFF,
                              verbose=True):
    """
    Send file priority request message via UDP.

    Args:
        digital_process_log (int): Digital process log priority (default: 1)
        remote_sensing_file (int): Remote sensing file priority (default: 2)
        spectrum_noise_file (int): Spectrum noise file priority (default: 3)
        history_telemetry (int): History telemetry priority (default: 4)
        feedlink_telemetry (int): Feedlink telemetry priority (default: 5)
        reserved (int): Reserved field (default: 0xFF)
        verbose (bool): Print debug information (default: True)

    Returns:
        bool: True if message sent successfully, False otherwise
    """
    try:
        # Create payload
        payload = DataPayload(
            command_code=COMMAND_CODE,
            digitalProcessLog=digital_process_log,
            remoteSensingFile=remote_sensing_file,
            spectrumNoiseFile=spectrum_noise_file,
            historyTelemetry=history_telemetry,
            feedlinkTelemetry=feedlink_telemetry,
            reserved=reserved
        )
        data_payload = payload.to_bytes()

        # Header construction
        data_len = len(data_payload) - 1  # As per agreement
        header = struct.pack('!H', 0xEB90)
        header += struct.pack('!H', (VERSION << 13) | (TYPE << 12) | (SECONDARY_HEADER_FLAG << 11) | APID)
        header += struct.pack('!H', (GROUP_FLAG << 14) | SOURCE_SEQ_COUNT)
        header += struct.pack('!H', data_len)

        if verbose:
            print(f"Header length (bytes): {len(header)}")

        # Message assembly
        message = header + data_payload
        crc = calculate_crc_two_bytes(message)
        if verbose:
            print(f"Calculated CRC: {crc}")
        message += struct.pack('!H', crc)
        if verbose:
            print(f"CRC position (bytes): {len(message) - 2}-{len(message) - 1}")

        # Send UDP message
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
    # Send the message using the function with default values
    try:
        success = send_file_priority_request()
        if not success:
            sys.exit(1)
    except KeyboardInterrupt:
        print("Stopped sending messages.")
        sys.exit(1)

# Execute main function when script is run directly
if __name__ == "__main__":
    main()
