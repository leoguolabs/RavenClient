#!/usr/bin/env python3
"""
LX10 Configuration Generator with Custom Start Time (UTC Format)

This module generates LX10 satellite configuration files with user-specified
start times in standard UTC format (YYYY-MM-DD HH:MM:SS or YYYY-MM-DD).

Key Features:
- Accept UTC time strings instead of BeiDou seconds
- Support both date-only and date-time formats
- Automatic conversion to BeiDou time internally
- Customizable task parameters (duration, work modes, etc.)

Usage Example:
    from lx10cfg_generator_custom_start import generate_lx10_config_custom_start

    generate_lx10_config_custom_start(
        output_path="/mnt/data/xml/lx10cfg.dat",
        start_time_utc="2025-05-15 12:30:00",  # UTC format
        duration_minutes=30,
        work_modes=["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"],
        verbose=True
    )

Time Format:
- Full format: "YYYY-MM-DD HH:MM:SS" (e.g., "2025-05-15 12:30:00")
- Date only: "YYYY-MM-DD" (defaults to 00:00:00, e.g., "2025-05-15")

Note:
- All times are in UTC timezone
- Internally converts to BeiDou time (seconds since 2006-01-01 00:00:00 UTC)
- BeiDou epoch: 2006-01-01 00:00:00 UTC
"""

import os
import sys
import math
import struct
from datetime import datetime, timedelta

from . import lx10cfg_generator as base

# BeiDou time epoch (2006-01-01 00:00:00 UTC)
BEIDOU_EPOCH = datetime(2006, 1, 1)


def validate_utc_time_format(utc_time_str):
    """
    Validate UTC time string format and return detailed check results.

    Args:
        utc_time_str: UTC time string to validate

    Returns:
        dict: Validation result with the following structure:
            {
                'valid': bool,              # True if format is valid
                'format_type': str,         # 'datetime' or 'date' or 'unknown'
                'parsed_datetime': datetime or None,  # Parsed datetime object
                'beidou_seconds': int or None,  # Converted BeiDou seconds
                'error_message': str or None,   # Error message if invalid
                'original_input': str,      # Original input string
                'checks': {                 # Detailed validation checks
                    'not_empty': bool,
                    'format_match': bool,
                    'date_valid': bool,
                    'time_valid': bool,
                    'in_valid_range': bool
                }
            }

    Examples:
        >>> result = validate_utc_time_format("2025-05-15 12:30:00")
        >>> result['valid']
        True
        >>> result['beidou_seconds']
        611238600
    """
    result = {
        'valid': False,
        'format_type': 'unknown',
        'parsed_datetime': None,
        'beidou_seconds': None,
        'error_message': None,
        'original_input': utc_time_str,
        'checks': {
            'not_empty': False,
            'format_match': False,
            'date_valid': False,
            'time_valid': False,
            'in_valid_range': False
        }
    }

    # Check if empty
    if not utc_time_str or not isinstance(utc_time_str, str):
        result['error_message'] = 'Input is empty or not a string'
        return result

    result['checks']['not_empty'] = True
    utc_time_str = utc_time_str.strip()

    # Try to parse the time string
    try:
        if " " in utc_time_str:
            # Try parsing with time (YYYY-MM-DD HH:MM:SS)
            result['format_type'] = 'datetime'
            result['checks']['format_match'] = True

            utc_dt = datetime.strptime(utc_time_str, "%Y-%m-%d %H:%M:%S")
            result['checks']['date_valid'] = True
            result['checks']['time_valid'] = True

        else:
            # Try parsing date only (YYYY-MM-DD)
            result['format_type'] = 'date'
            result['checks']['format_match'] = True

            utc_dt = datetime.strptime(utc_time_str, "%Y-%m-%d")
            result['checks']['date_valid'] = True
            result['checks']['time_valid'] = True  # Time defaults to 00:00:00

        result['parsed_datetime'] = utc_dt

        # Validate the parsed datetime is in reasonable range
        # BeiDou epoch: 2006-01-01, check if date is after that
        if utc_dt < BEIDOU_EPOCH:
            result['error_message'] = f'Date {utc_time_str} is before BeiDou epoch (2006-01-01 00:00:00 UTC)'
            return result

        # Check if date is not too far in the future (e.g., year 2100)
        max_date = datetime(2100, 1, 1)
        if utc_dt > max_date:
            result['error_message'] = f'Date {utc_time_str} is too far in the future (after 2100-01-01)'
            return result

        result['checks']['in_valid_range'] = True

        # Calculate BeiDou seconds
        beidou_seconds = int((utc_dt - BEIDOU_EPOCH).total_seconds())
        result['beidou_seconds'] = beidou_seconds

        # All checks passed
        result['valid'] = True

    except ValueError as e:
        result['checks']['date_valid'] = False
        result['error_message'] = f'Invalid time format: {str(e)}. Expected "YYYY-MM-DD HH:MM:SS" or "YYYY-MM-DD"'
    except Exception as e:
        result['error_message'] = f'Unexpected error during validation: {str(e)}'

    return result


def utc_to_beidou_seconds(utc_time_str):
    """
    Convert UTC time string to BeiDou seconds.

    Args:
        utc_time_str: UTC time in format "YYYY-MM-DD HH:MM:SS" or "YYYY-MM-DD"

    Returns:
        int: BeiDou time in seconds since 2006-01-01 00:00:00 UTC

    Raises:
        ValueError: If the time format is invalid

    Examples:
        >>> utc_to_beidou_seconds("2025-05-15 12:30:00")
        611238600
        >>> utc_to_beidou_seconds("2025-05-15")
        611193600
    """
    validation_result = validate_utc_time_format(utc_time_str)

    if not validation_result['valid']:
        raise ValueError(validation_result['error_message'])

    return validation_result['beidou_seconds']


class CustomGazeWaveInfo:
    """与原始生成器一致的波位打包逻辑，可接收自定义位置。"""

    def __init__(self, custom_positions=None, ldpc_ip_test_mode=0, polar_algo_select=0, verbose=False):
        self.traffic_beam_num = 4
        self.wave_info = []

        if custom_positions:
            for i, pos in enumerate(custom_positions[: base.MAX_GAZE_WAVE]):
                if len(pos) < 6:
                    if verbose:
                        print(f"Warning: position #{i} expected 6 fields, got {len(pos)}")
                    continue
                beam_id = int(pos[0])
                beam_type = int(pos[1])
                enable = 1 if pos[2] else 0
                longitude = float(pos[3])
                latitude = float(pos[4])
                altitude = float(pos[5])
                self.wave_info.append((beam_id, beam_type, enable, longitude, latitude, altitude))

            # 补齐到 MAX_GAZE_WAVE
            while len(self.wave_info) < base.MAX_GAZE_WAVE:
                self.wave_info.append((0, 0, 0, 0.0, 0.0, 0.0))
        else:
            # 沿用默认自动生成的波位
            start_latitude = 31.0
            start_longitude = 120.0
            altitude = 7.161
            interval_km = 21.213
            for j in range(base.MAX_GAZE_WAVE):
                latitude_offset = interval_km / 111.0
                longitude_offset = interval_km / (111.0 * math.cos(math.radians(start_latitude)))
                latitude = start_latitude + j * latitude_offset
                longitude = start_longitude + j * longitude_offset
                beam_id = j + 1
                beam_type = 1
                enable = 1 if j < 4 else 0
                self.wave_info.append((beam_id, beam_type, enable, longitude, latitude, altitude))

        self.ldpc_ip_test_mode = ldpc_ip_test_mode
        self.polar_algo_select = polar_algo_select

    def pack(self):
        packed_data = struct.pack("<B", self.traffic_beam_num)
        for wave in self.wave_info:
            beam_id, beam_type, enable, longitude, latitude, altitude = wave
            packed_data += struct.pack("<B B B d d d", beam_id, beam_type, enable, longitude, latitude, altitude)
        packed_data += struct.pack("<B", self.ldpc_ip_test_mode)
        packed_data += struct.pack("<B", self.polar_algo_select)
        return packed_data


def generate_lx10_config_custom_start(
    *,
    output_path="/mnt/data/xml/lx10cfg.dat",
    start_time_utc=None,
    duration_minutes=10,
    work_modes=None,
    core_network_mode="GALAXYSPACE_CORE",
    gateway_longitude=120.958698,
    gateway_latitude=31.8877,
    gateway_altitude=31.96,
    satellite_sideways_angle=180.1,
    dvb_antenna_in_use=1,
    gaze_wave_positions=None,
    ldpc_ip_test_mode=0,
    polar_algo_select=0,
    starlink_signal_strength_threshold=0,
    starlink_signal_strength_threshold2=100,
    nav_message_enable=True,
    verbose=False,
):
    """
    Generate LX10 configuration file with single task.

    Args:
        output_path: Output file path for the configuration
        start_time_utc: Task start time in UTC format "YYYY-MM-DD HH:MM:SS" or "YYYY-MM-DD"
        duration_minutes: Task duration in minutes
        work_modes: List of work modes to enable
        core_network_mode: Core network mode selection
        gateway_longitude: Gateway longitude coordinate
        gateway_latitude: Gateway latitude coordinate
        gateway_altitude: Gateway altitude in meters
        satellite_sideways_angle: Satellite sideways angle
        dvb_antenna_in_use: DVB antenna selection (1 or 2)
        gaze_wave_positions: Custom gaze wave positions
        ldpc_ip_test_mode: LDPC IP test mode
        polar_algo_select: Polar algorithm selection
        starlink_signal_strength_threshold: Starlink signal strength threshold (lower)
        starlink_signal_strength_threshold2: Starlink signal strength threshold (upper)
        nav_message_enable: Enable navigation message
        verbose: Enable verbose output

    Returns:
        str: Path to the generated configuration file

    Example:
        >>> generate_lx10_config_custom_start(
        ...     start_time_utc="2025-05-15 12:30:00",
        ...     duration_minutes=20
        ... )
    """
    if work_modes is None:
        work_modes = ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"]

    if start_time_utc is None:
        raise ValueError("start_time_utc is required. Format: 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DD'")

    # Convert UTC time string to BeiDou seconds
    start_time = utc_to_beidou_seconds(start_time_utc)
    task = base.TestTaskConfig(0, beidou_time_seconds=start_time)
    task.start_time = start_time
    task.end_time = task.start_time + int(duration_minutes * 60)
    task.core_mode = base.enumCoreNetworkMode.get(core_network_mode, base.enumCoreNetworkMode["GALAXYSPACE_CORE"])
    task.gateway_longitude = gateway_longitude
    task.gateway_latitude = gateway_latitude
    task.gateway_altitude = gateway_altitude
    task.satellite_sideways_angle = satellite_sideways_angle
    task.dvb_antenna_in_use = dvb_antenna_in_use
    task.gaze_wave_info = CustomGazeWaveInfo(
        custom_positions=gaze_wave_positions,
        ldpc_ip_test_mode=ldpc_ip_test_mode,
        polar_algo_select=polar_algo_select,
        verbose=verbose,
    )
    task.starlink_signal_strength_threshold = starlink_signal_strength_threshold
    task.starlink_signal_strength_threshold2 = starlink_signal_strength_threshold2
    task.nav_message_enable = 1 if nav_message_enable else 0

    task.work_mode_mask = 0
    for mode in work_modes:
        if mode not in base.workModeFlagByModeName:
            if verbose:
                print(f"Warning: Unknown work mode '{mode}', skipping.")
            continue
        task.work_mode_mask |= base.workModeFlagByModeName[mode]

    enabled_bits = bin(task.work_mode_mask).count("1")
    if enabled_bits > 1:
        task.work_mode = base.enumGnbWorkMode["MULTI_MODE"]
    elif enabled_bits == 1 and work_modes and work_modes[0] in base.enumGnbWorkMode:
        task.work_mode = base.enumGnbWorkMode[work_modes[0]]
    else:
        task.work_mode = base.enumGnbWorkMode["REGULAR_NTN_MODE"]

    plan = base.TestPlanConfig()
    plan.valid_tasks_count = 1
    plan.tasks = [task]
    packed_data = plan.pack()

    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)
    with open(output_path, "wb") as fh:
        fh.write(packed_data)

    if verbose:
        print(f"LX10 configuration generated: {output_path}")
        print("Tasks: 1")
        print(f"Start time (UTC): {start_time_utc}")
        print(f"Start time (BeiDou seconds): {start_time}")
        print(f"End time (BeiDou seconds): {task.end_time}")
        print(f"Duration: {duration_minutes} minutes")
        print(f"Work modes: {work_modes}")
        print(f"Core network mode: {core_network_mode}")
        print(f"File size: {len(packed_data)} bytes")
    return output_path


def main():
    """Example usage of the configuration generator with UTC time format."""
    output_path = "/mnt/data/xml/lx10cfg.dat"

    # Task start time in UTC format (YYYY-MM-DD HH:MM:SS)
    start_time_utc = "2025-05-15 12:30:00"  # Example: May 15, 2025 at 12:30:00 UTC
    # Or use date only format: "2025-05-15" (defaults to 00:00:00)

    duration_minutes = 20
    work_modes = ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"]
    core_network_mode = "GALAXYSPACE_CORE"
    gateway_longitude = 120.958698
    gateway_latitude = 31.8877
    gateway_altitude = 31.96
    satellite_sideways_angle = 180.1
    dvb_antenna_in_use = 1
    gaze_wave_positions = [
        [1, 1, True, 120.0, 31.0, 7.161],
        [2, 1, True, 120.0, 31.0, 7.161],
        [3, 1, True, 120.0, 31.0, 7.161],
        [4, 1, True, 120.0, 31.0, 7.161],
        [5, 1, False, 0.0, 0.0, 0.0],
        [6, 1, False, 0.0, 0.0, 0.0],
        [7, 1, False, 0.0, 0.0, 0.0],
        [8, 1, False, 0.0, 0.0, 0.0],
    ]
    ldpc_ip_test_mode = 0
    polar_algo_select = 0
    starlink_signal_strength_threshold = 0
    starlink_signal_strength_threshold2 = 100
    nav_message_enable = True
    verbose = True

    try:
        output_path = generate_lx10_config_custom_start(
            output_path=output_path,
            start_time_utc=start_time_utc,
            duration_minutes=duration_minutes,
            work_modes=work_modes,
            core_network_mode=core_network_mode,
            gateway_longitude=gateway_longitude,
            gateway_latitude=gateway_latitude,
            gateway_altitude=gateway_altitude,
            satellite_sideways_angle=satellite_sideways_angle,
            dvb_antenna_in_use=dvb_antenna_in_use,
            gaze_wave_positions=gaze_wave_positions,
            ldpc_ip_test_mode=ldpc_ip_test_mode,
            polar_algo_select=polar_algo_select,
            starlink_signal_strength_threshold=starlink_signal_strength_threshold,
            starlink_signal_strength_threshold2=starlink_signal_strength_threshold2,
            nav_message_enable=nav_message_enable,
            verbose=verbose,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Configuration generation failed: {exc}", file=sys.stderr)
        return 2

    if verbose:
        print(f"Configuration written to: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
