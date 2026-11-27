"""Send the fading trigger mode over the workstation SCPI connection."""

import os
import socket
import time

from .runtime_settings import port_setting


def send_fading_slide_trigger_mode(mode):
    """
    Send FADing:SLIDe:TRIGger:MODE command to set multi-path dynamic sliding playback trigger mode

    Args:
        mode (int): Trigger mode value
                   0 - Internal trigger
                   1 - External trigger
                   2 - GPS trigger
                   3 - NTP trigger
                   4 - Program control trigger

    Returns:
        tuple: (status_code, result_data)
               status_code: 0 for success, other values for error codes
               result_data: response data from device
    """
    host = os.environ.get("RAVEN_LX10_SCPI_IP", "10.10.1.20")
    port = port_setting("RAVEN_LX10_SCPI_PORT", 5025)
    source_ip = os.environ.get("RAVEN_LX10_SCPI_SOURCE_IP")

    try:
        # SCPI Command format: FADing:SLIDe:TRIGger:MODE <mode>
        inputData = f"FADing:SLIDe:TRIGger:MODE {mode}\n"
        with socket.create_connection((host, port), timeout=30, source_address=(source_ip, 0) if source_ip else None) as client:
            client.sendall(inputData.encode())
            recvdata = client.recv(8192)

        localTime = time.asctime(time.localtime(time.time()))
        response = recvdata.decode().strip()

        print(f"[{localTime}] Sent command: {inputData.strip()}")
        print(f"[{localTime}] Response: {response}")

        # Parse response format: {<StatusCode> [<Results>]}
        if response:
            parts = response.split(' ', 1)
            status_code = int(parts[0]) if parts[0].isdigit() else -1
            result_data = parts[1] if len(parts) > 1 else ""
            return status_code, result_data
        else:
            return -1, "No response received"

    except Exception as e:
        print(f"Error: {e}")
        return -1, str(e)
