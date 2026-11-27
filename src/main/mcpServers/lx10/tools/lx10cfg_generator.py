#!/usr/bin/env python3

import struct
import os
import math
from datetime import datetime

import warnings

# Ignore DeprecationWarning
warnings.filterwarnings("ignore", category=DeprecationWarning)

# Beidou epoch definition (will be used in function)
BEIDOU_EPOCH = datetime(2006, 1, 1)

# 基站工作模式枚举类型，与C头文件保持一致 (see P_OAM_Lx10TestCfg.h)
# Enumeration for GNB work modes
enumGnbWorkMode = {
    "REGULAR_NTN_MODE": 0x10,             # 10H: 常规NTN基站模式 (Regular NTN base station mode)
    "CHANNEL_ALGORITHM_TEST_MODE": 0xA1,  # A1H: 信道算法验证模式 (Channel algorithm test mode)
    "STARLINK_SPECTRUM_MODE": 0xA2,       # A2H: StarLink频谱检测模式 (StarLink spectrum detection mode)
    "PENGCHENG_BASEBAND_TEST": 0xA3,      # A3H: 鹏城专用基带在轨测试 (Pengcheng dedicated baseband in-orbit test mode)
    "KA_PHASED_ARRAY_TEST": 0xA4,         # A4H: 星载Ka相控阵天线透传测试 (Ka-band phased array antenna bypass test mode)
    "TERMINAL_SIGNAL_BYPASS_MODE": 0xB1,  # B1H: 终端信号透传模式 (Terminal signal bypass mode)
    "MULTI_MODE": 0x100                   # 100H: 多工作模式 (Multi work mode)
}

# 多工作模式按位标志，与C头文件保持一致 (enumGnbWorkModeFlag)
# Bitmask flags for multiple GNB work modes
# 每个位代表一个工作模式，可以使用按位或运算同时启用多个模式
# Each bit represents one work mode. Use bitwise OR to enable multiple modes simultaneously
workModeFlagByModeName = {
    "REGULAR_NTN_MODE": (1 << 0),             # 常规NTN基站模式 (Regular NTN base station mode)
    "CHANNEL_ALGORITHM_TEST_MODE": (1 << 1),  # 信道算法验证模式 (Channel algorithm test mode)
    "STARLINK_SPECTRUM_MODE": (1 << 2),       # StarLink频谱检测模式 (StarLink spectrum detection mode)
    "PENGCHENG_BASEBAND_TEST": (1 << 3),      # 鹏城专用基带在轨测试 (Pengcheng dedicated baseband in-orbit test mode)
    "KA_PHASED_ARRAY_TEST": (1 << 4),         # 星载Ka相控阵天线透传测试 (Ka-band phased array antenna bypass test mode)
    "TERMINAL_SIGNAL_BYPASS_MODE": (1 << 5),  # 终端信号透传模式 (Terminal signal bypass mode)
}

# 核心网启动模式枚举类型 (Core network startup mode enumeration)
enumCoreNetworkMode = {
    "NO_CORE_NETWORK": 0x00,   # 00H: 不启动任何核心网 (Do not start any core network)
    "GALAXYSPACE_CORE": 0x01,  # 01H: 仅启动银河航天核心网 (Start GalaxySpace core network only)
    "PENGCHENG_CORE": 0x02,    # 02H: 仅启动鹏城实验室核心网 (Start Pengcheng Lab core network only)
    "DUAL_CORE_NETWORK": 0x03  # 03H: 同时启动银河航天和鹏城实验室核心网 (Start both GalaxySpace and Pengcheng Lab core networks)
}

MAX_TASK_NAME = 32  # 定义任务名称的最大长度 (Maximum length of task name)
MAX_GAZE_WAVE = 8   # 最大波位数 (Maximum number of gaze waves)

class GazeWaveInfo:
    """波位凝视信息结构体 (Gaze wave information structure)
    数组最大长度为8，即最大支持8个波位 (Max array length is 8)
    """
    def __init__(self):
        self.traffic_beam_num = 4    # 业务波束数量 (Number of traffic beams)
        self.wave_info = []
        start_latitude = 31.0
        start_longitude = 120.0
        altitude = 7.161      # 波位海拔高度 (Wave altitude)
        interval_km = 21.213  # 间隔约30公里（考虑等腰直角三角形）

        for j in range(MAX_GAZE_WAVE):
            # 纬度每度约111公里
            latitude_offset = interval_km / 111.0
            # 经度距离取决于当前纬度
            longitude_offset = interval_km / (111.0 * math.cos(math.radians(start_latitude)))
            latitude = start_latitude + j * latitude_offset    # 波位纬度 (Wave latitude)
            longitude = start_longitude + j * longitude_offset  # 波位经度 (Wave longitude)

            # WavePositionInfo structure: beam_id, beam_type, enable, wave_longitude, wave_latitude, wave_altitude
            beam_id = j + 1      # 波束ID (Beam ID)
            beam_type = 1        # 波束类型 (Beam type)
            enable = 1 if j < 4 else 0  # 是否启用 (Enable/disable) - enable first 4 waves by default
            self.wave_info.append((beam_id, beam_type, enable, longitude, latitude, altitude))

        # LDPC IP测试模式: 0-关闭(off); 1-开启(普通; normal); 2-开启(鹏城; Pengcheng)
        self.ldpc_ip_test_mode = 0
        # Polar算法选择
        self.polar_algo_select = 0

    def pack(self):
        """打包波位信息为二进制数据
        按照C结构体顺序：traffic_beam_num, wave_info[MAX_GAZE_WAVE], ldpc_ip_test_mode
        每个wave_info包含：beam_id(uint8), beam_type(uint8), enable(bool), wave_longitude(double), wave_latitude(double), wave_altitude(double)
        """
        # 先打包 traffic_beam_num
        packed_data = struct.pack('<B', self.traffic_beam_num)

        # 然后打包所有波位信息
        for wave in self.wave_info:
            beam_id, beam_type, enable, longitude, latitude, altitude = wave
            packed_data += struct.pack('<B B B d d d', beam_id, beam_type, enable, longitude, latitude, altitude)

        # 最后打包 ldpc_ip_test_mode 与 polar_algo_select
        packed_data += struct.pack('<B', self.ldpc_ip_test_mode)
        packed_data += struct.pack('<B', self.polar_algo_select)

        return packed_data

class KaBypassModeConfig:
    """Ka-band phased array antenna bypass mode configuration structure"""
    def __init__(self):
        # Default configuration: TX1->RX2, TX2->RX1, CH1/CH2 bypass mode
        self.tx_ch1_to_rx = 2  # TX Channel 1 -> RX Channel 2
        self.tx_ch2_to_rx = 1  # TX Channel 2 -> RX Channel 1
        self.tx_ch3_to_rx = 1  # TX Channel 3 -> RX Channel 1 (not actively used)
        self.tx_ch4_to_rx = 1  # TX Channel 4 -> RX Channel 1 (not actively used)
        self.ch1_mode = 1      # Channel 1: bypass mode
        self.ch2_mode = 1      # Channel 2: bypass mode
        self.ch3_mode = 0      # Channel 3: normal service mode
        self.ch4_mode = 0      # Channel 4: normal service mode

    def pack(self):
        """Pack Ka bypass mode configuration to binary data"""
        return struct.pack('<B B B B B B B B',
                          self.tx_ch1_to_rx,
                          self.tx_ch2_to_rx,
                          self.tx_ch3_to_rx,
                          self.tx_ch4_to_rx,
                          self.ch1_mode,
                          self.ch2_mode,
                          self.ch3_mode,
                          self.ch4_mode)

class TestTaskConfig:
    """测试任务配置结构体 (Configuration for test tasks)"""
    def __init__(self, index, beidou_time_seconds=None):
        base_name = f"Task{index+1}"
        self.task_name = (base_name[:MAX_TASK_NAME]).ljust(MAX_TASK_NAME, '\0')  # 测试任务名称 (Test task name)
        # Use provided beidou_time_seconds or calculate current time if not provided
        if beidou_time_seconds is None:
            current_utc_time = datetime.utcnow()
            beidou_time_seconds = int((current_utc_time - BEIDOU_EPOCH).total_seconds())
        self.start_time = beidou_time_seconds + 60                               # 任务开始时间（北斗时） (Task start time in Beidou time)
        self.end_time = beidou_time_seconds + 60 + (60 * 10)                     # 任务结束时间（北斗时） (Task end time in Beidou time)
        self.work_mode = enumGnbWorkMode["REGULAR_NTN_MODE"]                     # 单一工作模式（兼容字段） (Single work mode - legacy/compat)
        # 工作模式掩码（多工作模式） (Work mode mask - multiple work modes)
        # Example of multi-mode: enable REGULAR_NTN_MODE and STARLINK_SPECTRUM_MODE simultaneously
        self.work_mode_mask = (workModeFlagByModeName["REGULAR_NTN_MODE"] |
                               workModeFlagByModeName["STARLINK_SPECTRUM_MODE"])
        self.core_mode = enumCoreNetworkMode["GALAXYSPACE_CORE"]                 # 核心网模式指示 (Core network mode indication)

        # 信关站信息 (Gateway station information)
        self.gateway_longitude = 120.958698  # 信关站经度 (Gateway longitude)
        self.gateway_latitude = 31.8877      # 信关站纬度 (Gateway latitude)
        self.gateway_altitude = 31.96        # 信关站海拔高度 (Gateway altitude)

        # 姿轨控载荷信息 (Attitude and orbit control payload information)
        self.satellite_sideways_angle = 180.1  # 卫星侧摆角 (Satellite sideways angle in degrees)
        self.dvb_antenna_in_use = 1          # DVB天线编号 (DVB antenna number in use)

        # 基带处理组件具体任务参数 (Specific parameters for baseband processing components)
        self.gaze_wave_info = GazeWaveInfo()  # 波位凝视信息 (Gaze wave information)

        # StarLink频谱检测模式配置 (StarLink spectrum detection mode configuration)
        self.starlink_signal_strength_threshold = 0   # 判断信号强度门限值 (Signal strength threshold for judgment)
        self.starlink_signal_strength_threshold2 = 0  # 判断信号强度门限值2 (Signal strength threshold for judgment2)

        # 导航电文是否开启：1 开启，0 关闭 (Navigation message broadcast enable flag: 1 enabled, 0 disabled)
        self.nav_message_enable = 1

        # Ka相控阵天线透传模式配置 (Ka-band phased array antenna bypass mode configuration)
        self.ka_bypass_cfg = KaBypassModeConfig()

    def pack(self):
        """打包测试任务配置为二进制数据
        顺序严格对齐C结构体定义，按1字节对齐 (#pragma pack(1))
        """
        # 任务基础信息 (Basic information of tasks)
        packed_data = struct.pack(f'<{MAX_TASK_NAME}s I I I I I d d d f B',
                                  self.task_name.encode('utf-8'),
                                  self.start_time,
                                  self.end_time,
                                  self.work_mode,
                                  self.work_mode_mask,
                                  self.core_mode,
                                  self.gateway_longitude,
                                  self.gateway_latitude,
                                  self.gateway_altitude,
                                  self.satellite_sideways_angle,
                                  self.dvb_antenna_in_use)

        # 添加波位凝视信息
        packed_data += self.gaze_wave_info.pack()

        # 添加 StarLink 频谱检测参数 (uint32_t: 0..4294967295)
        t1 = int(self.starlink_signal_strength_threshold)
        t2 = int(self.starlink_signal_strength_threshold2)
        t1 = max(0, min(4294967295, t1))  # Clamp to uint32 range
        t2 = max(0, min(4294967295, t2))  # Clamp to uint32 range
        packed_data += struct.pack('<I I', t1, t2)

        # 添加导航电文开关
        packed_data += struct.pack('<B', self.nav_message_enable)

        # 添加 Ka bypass 模式配置
        packed_data += self.ka_bypass_cfg.pack()

        return packed_data

class TestPlanConfig:
    """测试计划配置结构体 (Configuration for test plans)"""
    def __init__(self):
        self.version = "1.0".ljust(4, '\0')                                      # 配置文件版本号 (The version of this config file)
        self.valid_tasks_count = 1                                               # 有效任务数 (Number of valid tasks)
        self.tasks = [TestTaskConfig(i) for i in range(self.valid_tasks_count)]  # 测试任务数组 (Array of test tasks)

    def pack(self):
        """打包测试计划配置为二进制数据"""
        packed_data = struct.pack('<4s I', self.version.encode('utf-8'), self.valid_tasks_count)
        for task in self.tasks:
            packed_data += task.pack()
        return packed_data

def generate_test_data(file_path):
    """生成测试配置数据并写入文件

    Args:
        file_path (str): 输出文件路径 (Output file path)
    """
    test_plan = TestPlanConfig()
    packed_data = test_plan.pack()

    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    with open(file_path, 'wb') as file:
        file.write(packed_data)

def generate_lx10_config(task_count=1,
                        start_time_offset=60,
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
                        ka_bypass_tx_ch1_to_rx=2,
                        ka_bypass_tx_ch2_to_rx=1,
                        ka_bypass_tx_ch3_to_rx=1,
                        ka_bypass_tx_ch4_to_rx=1,
                        ka_bypass_ch1_mode=1,
                        ka_bypass_ch2_mode=1,
                        ka_bypass_ch3_mode=0,
                        ka_bypass_ch4_mode=0,
                        verbose=True,
                        multi_task_work_modes=None,
                        output_path=None):
    """
    Generate LX10 configuration file with customizable parameters.
    Output file is always saved to: /mnt/data/xml/lx10cfg.dat

    Args:
        task_count (int): Number of tasks to generate (default: 1)
        start_time_offset (int): Task start time offset in seconds from current time (default: 60)
        duration_minutes (int): Task duration in minutes (default: 10)
        work_modes (list): List of work mode names to enable (default: ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"])
        core_network_mode (str): Core network mode name (default: "GALAXYSPACE_CORE")
        gateway_longitude (float): Gateway longitude (default: 120.958698)
        gateway_latitude (float): Gateway latitude (default: 31.8877)
        gateway_altitude (float): Gateway altitude (default: 31.96)
        satellite_sideways_angle (float): Satellite sideways angle (default: 0.0)
        dvb_antenna_in_use (int): DVB antenna in use flag (default: 0)
        gaze_wave_positions (list): List of up to 8 gaze wave positions, each as (longitude, latitude, altitude) tuple
                                   (default: None, will use auto-generated positions)
        ldpc_ip_test_mode (int): LDPC IP test mode: 0-Off, 1-Normal, 2-Pengcheng (default: 0)
        polar_algo_select (int): Polar algorithm selection (default: 0)
        starlink_signal_strength_threshold (int): StarLink signal strength threshold for judgment (default: 0)
        starlink_signal_strength_threshold2 (int): StarLink signal strength threshold for judgment2 (default: 100)
        nav_message_enable (bool): Enable navigation message broadcast (default: True)
        ka_bypass_tx_ch1_to_rx (int): Ka bypass TX channel 1 to RX channel mapping (1-4, default: 2)
        ka_bypass_tx_ch2_to_rx (int): Ka bypass TX channel 2 to RX channel mapping (1-4, default: 1)
        ka_bypass_tx_ch3_to_rx (int): Ka bypass TX channel 3 to RX channel mapping (1-4, default: 1)
        ka_bypass_tx_ch4_to_rx (int): Ka bypass TX channel 4 to RX channel mapping (1-4, default: 1)
        ka_bypass_ch1_mode (int): Ka bypass channel 1 mode: 0-normal service, 1-bypass mode (default: 1)
        ka_bypass_ch2_mode (int): Ka bypass channel 2 mode: 0-normal service, 1-bypass mode (default: 1)
        ka_bypass_ch3_mode (int): Ka bypass channel 3 mode: 0-normal service, 1-bypass mode (default: 0)
        ka_bypass_ch4_mode (int): Ka bypass channel 4 mode: 0-normal service, 1-bypass mode (default: 0)
        verbose (bool): Print debug information (default: True)
        multi_task_work_modes (list): Per-task work mode configuration (2D array). Only used when task_count > 1.
                                       Outer array length must equal task_count. If not provided, all tasks use work_modes.
                                       Example: When task_count=3, can be set as:
                                       [["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"], ["STARLINK_SPECTRUM_MODE"], ["REGULAR_NTN_MODE", "CHANNEL_ALGORITHM_TEST_MODE"]]
                                       Task 1 uses both REGULAR_NTN_MODE and STARLINK_SPECTRUM_MODE,
                                       Task 2 uses only STARLINK_SPECTRUM_MODE,
                                       Task 3 uses both REGULAR_NTN_MODE and CHANNEL_ALGORITHM_TEST_MODE

    Returns:
        bool: True if file generated successfully, False otherwise
    """
    try:
        # Calculate current Beidou time (seconds since 2006-01-01)
        current_utc_time = datetime.utcnow()
        beidou_time_seconds = int((current_utc_time - BEIDOU_EPOCH).total_seconds())

        if verbose:
            print(f"Current UTC time: {current_utc_time}")
            print(f"Current Beidou time: {beidou_time_seconds} seconds")

        # Fixed output path
        allow_fallback = output_path is None
        output_path = output_path or "/mnt/data/xml/lx10cfg.dat"

        if work_modes is None:
            work_modes = ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"]

        # Validate work modes
        for mode in work_modes:
            if mode not in workModeFlagByModeName:
                if verbose:
                    print(f"Warning: Unknown work mode '{mode}', ignoring.")
                work_modes.remove(mode)

        # Validate core network mode
        if core_network_mode not in enumCoreNetworkMode:
            if verbose:
                print(f"Warning: Unknown core network mode '{core_network_mode}', using default 'GALAXYSPACE_CORE'")
            core_network_mode = "GALAXYSPACE_CORE"

        # Create custom gaze wave info class if custom positions provided
        class CustomGazeWaveInfo:
            """Custom gaze wave information with user-provided positions"""
            def __init__(self, custom_positions=None):
                self.traffic_beam_num = 4    # 业务波束数量 (Number of traffic beams)
                self.wave_info = []

                if custom_positions and len(custom_positions) > 0:
                    # Use user-provided positions (up to MAX_GAZE_WAVE)
                    for i, pos in enumerate(custom_positions[:MAX_GAZE_WAVE]):
                        if len(pos) >= 6:  # Ensure tuple has at least 6 elements: beam_id, beam_type, enable, longitude, latitude, altitude
                            beam_id = int(pos[0])      # 波束ID (Beam ID)
                            beam_type = int(pos[1])    # 波束类型 (Beam type)
                            enable = bool(pos[2])      # 是否启用 (Enable/disable)
                            longitude = float(pos[3])  # 经度 (Longitude)
                            latitude = float(pos[4])   # 纬度 (Latitude)
                            altitude = float(pos[5])   # 海拔 (Altitude)
                            self.wave_info.append((beam_id, beam_type, enable, longitude, latitude, altitude))
                        else:
                            if verbose:
                                print(f"Warning: Invalid position format at index {i}, expected [beam_id, beam_type, enable, longitude, latitude, altitude], skipping.")

                    # Fill remaining positions with zeros if needed
                    while len(self.wave_info) < MAX_GAZE_WAVE:
                        j = len(self.wave_info)
                        beam_id = 0      # 波束ID (Beam ID)
                        beam_type = 0        # 波束类型 (Beam type) - set to 0
                        enable = 0           # 是否启用 (Enable/disable) - set to 0
                        longitude = 0.0      # 经度 (Longitude) - set to 0
                        latitude = 0.0       # 纬度 (Latitude) - set to 0
                        altitude = 0.0       # 海拔 (Altitude) - set to 0
                        self.wave_info.append((beam_id, beam_type, enable, longitude, latitude, altitude))
                else:
                    # Use default auto-generated positions
                    start_latitude = 31.0
                    start_longitude = 120.0
                    altitude = 7.161
                    interval_km = 21.213

                    for j in range(MAX_GAZE_WAVE):
                        latitude_offset = interval_km / 111.0
                        longitude_offset = interval_km / (111.0 * math.cos(math.radians(start_latitude)))
                        latitude = start_latitude + j * latitude_offset
                        longitude = start_longitude + j * longitude_offset
                        beam_id = j + 1      # 波束ID (Beam ID)
                        beam_type = 1        # 波束类型 (Beam type)
                        enable = 1 if j < 4 else 0  # 是否启用 (Enable/disable) - enable first 4 waves by default
                        self.wave_info.append((beam_id, beam_type, enable, longitude, latitude, altitude))

                # LDPC IP测试模式: 0-关闭(off); 1-开启(普通; normal); 2-开启(鹏城; Pengcheng)
                self.ldpc_ip_test_mode = ldpc_ip_test_mode
                # Polar算法选择
                self.polar_algo_select = polar_algo_select

            def pack(self):
                """打包波位信息为二进制数据
                按照C结构体顺序：traffic_beam_num, wave_info[MAX_GAZE_WAVE], ldpc_ip_test_mode
                每个wave_info包含：beam_id(uint8), beam_type(uint8), enable(bool), wave_longitude(double), wave_latitude(double), wave_altitude(double)
                """
                # 先打包 traffic_beam_num
                packed_data = struct.pack('<B', self.traffic_beam_num)

                # 然后打包所有波位信息
                for wave in self.wave_info:
                    beam_id, beam_type, enable, longitude, latitude, altitude = wave
                    packed_data += struct.pack('<B B B d d d', beam_id, beam_type, enable, longitude, latitude, altitude)

                # 最后打包 ldpc_ip_test_mode 与 polar_algo_select
                packed_data += struct.pack('<B', self.ldpc_ip_test_mode)
                packed_data += struct.pack('<B', self.polar_algo_select)

                return packed_data

        # Create custom test plan configuration
        class CustomTestPlanConfig:
            def __init__(self):
                self.version = "1.0".ljust(4, '\0')
                self.valid_tasks_count = task_count
                self.tasks = []

                for i in range(task_count):
                    task = TestTaskConfig(i, beidou_time_seconds)

                    # Customize task parameters
                    # Each task starts after the previous task ends, with a 10-minute interval between tasks
                    # 每个任务在前一个任务结束后开始，任务之间间隔10分钟
                    # Task i start time = base_time + i * (task_duration + 10_minute_interval)
                    # 任务i的开始时间 = 基准时间 + i * (任务持续时间 + 10分钟间隔)
                    task.start_time = beidou_time_seconds + start_time_offset + i * (duration_minutes * 60 + 10 * 60)
                    task.end_time = task.start_time + (duration_minutes * 60)
                    task.core_mode = enumCoreNetworkMode[core_network_mode]
                    task.gateway_longitude = gateway_longitude
                    task.gateway_latitude = gateway_latitude
                    task.gateway_altitude = gateway_altitude
                    task.satellite_sideways_angle = satellite_sideways_angle
                    task.dvb_antenna_in_use = dvb_antenna_in_use
                    task.gaze_wave_info = CustomGazeWaveInfo(gaze_wave_positions)
                    task.starlink_signal_strength_threshold = starlink_signal_strength_threshold
                    task.starlink_signal_strength_threshold2 = starlink_signal_strength_threshold2
                    task.nav_message_enable = 1 if nav_message_enable else 0

                    # Set Ka bypass mode configuration
                    task.ka_bypass_cfg.tx_ch1_to_rx = ka_bypass_tx_ch1_to_rx
                    task.ka_bypass_cfg.tx_ch2_to_rx = ka_bypass_tx_ch2_to_rx
                    task.ka_bypass_cfg.tx_ch3_to_rx = ka_bypass_tx_ch3_to_rx
                    task.ka_bypass_cfg.tx_ch4_to_rx = ka_bypass_tx_ch4_to_rx
                    task.ka_bypass_cfg.ch1_mode = ka_bypass_ch1_mode
                    task.ka_bypass_cfg.ch2_mode = ka_bypass_ch2_mode
                    task.ka_bypass_cfg.ch3_mode = ka_bypass_ch3_mode
                    task.ka_bypass_cfg.ch4_mode = ka_bypass_ch4_mode

                    # Set work mode mask based on provided modes (per-task if specified)
                    task.work_mode_mask = 0
                    wmodes_for_task = work_modes
                    if multi_task_work_modes and isinstance(multi_task_work_modes, list) and i < len(multi_task_work_modes):
                        candidate = multi_task_work_modes[i]
                        if isinstance(candidate, list):
                            wmodes_for_task = candidate
                    for mode in wmodes_for_task:
                        if mode in workModeFlagByModeName:
                            task.work_mode_mask |= workModeFlagByModeName[mode]

                    # Set single work mode based on mask logic
                    # If more than one bit is enabled in work_mode_mask, use MULTI_MODE
                    enabled_bits = bin(task.work_mode_mask).count('1')
                    if enabled_bits > 1:
                        task.work_mode = enumGnbWorkMode["MULTI_MODE"]
                    elif enabled_bits == 1 and wmodes_for_task and wmodes_for_task[0] in enumGnbWorkMode:
                        task.work_mode = enumGnbWorkMode[wmodes_for_task[0]]
                    else:
                        task.work_mode = enumGnbWorkMode["REGULAR_NTN_MODE"]

                    self.tasks.append(task)

            def pack(self):
                packed_data = struct.pack('<4s I', self.version.encode('utf-8'), self.valid_tasks_count)
                for task in self.tasks:
                    packed_data += task.pack()
                return packed_data

        # Generate configuration
        test_plan = CustomTestPlanConfig()
        packed_data = test_plan.pack()

        # Write to file
        try:
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            with open(output_path, 'wb') as file:
                file.write(packed_data)
        except Exception:
            if not allow_fallback:
                raise
            try:
                fallback_path = "/tmp/lx10cfg.dat"
                os.makedirs(os.path.dirname(fallback_path), exist_ok=True)
                with open(fallback_path, 'wb') as file:
                    file.write(packed_data)
                if verbose:
                    print(f"Warning: Failed to write to {output_path}, used fallback path {fallback_path}")
                output_path = fallback_path
            except Exception as e2:
                if verbose:
                    print(f"Error generating LX10 configuration: {e2}")
                return False

        if verbose:
            print(f"LX10 configuration file generated successfully: {output_path}")
            print(f"Tasks count: {task_count}")
            print(f"Work modes: {work_modes}")
            print(f"Core network mode: {core_network_mode}")
            print(f"File size: {len(packed_data)} bytes")

        return True

    except Exception as e:
        if verbose:
            print(f"Error generating LX10 configuration: {e}")
        return False

def main():
    """
    主函数 - 生成LX10配置文件
    Main function - Generate LX10 configuration file

    本函数提供了几种预定义的测试场景配置，测试人员可以根据需要选择或修改参数。
    This function provides several predefined test scenario configurations that testers can choose or modify as needed.
    """
    print("=" * 80)
    print("LX10 配置文件生成器 (LX10 Configuration File Generator)")
    print("=" * 80)
    print()

    try:
        # ========================================
        # 测试配置参数 (Test Configuration Parameters)
        # ========================================
        # 测试人员可以根据需要修改以下参数
        # Testers can modify the following parameters as needed

        # 基础配置 (Basic Configuration)
        task_count = 1                    # 任务数量 (Number of tasks)
        start_time_offset = 60            # 任务开始时间偏移（秒）(Task start time offset in seconds)
        duration_minutes = 10             # 任务持续时间（分钟）(Task duration in minutes)

        # 工作模式配置 (Work Mode Configuration)
        # 可选模式 (Available modes):
        # - "REGULAR_NTN_MODE": 常规NTN基站模式 (Regular NTN base station mode)
        # - "CHANNEL_ALGORITHM_TEST_MODE": 信道算法验证模式 (Channel algorithm test mode)
        # - "STARLINK_SPECTRUM_MODE": StarLink频谱检测模式 (StarLink spectrum detection mode)
        # - "PENGCHENG_BASEBAND_TEST": 鹏城专用基带在轨测试 (Pengcheng dedicated baseband test)
        # - "KA_PHASED_ARRAY_TEST": 星载Ka相控阵天线透传测试 (Ka-band phased array antenna test)
        # - "TERMINAL_SIGNAL_BYPASS_MODE": 终端信号透传模式 (Terminal signal bypass mode)
        work_modes = ["REGULAR_NTN_MODE", "KA_PHASED_ARRAY_TEST"]

        # 核心网模式配置 (Core Network Mode Configuration)
        # 可选模式 (Available modes):
        # - "NO_CORE_NETWORK": 不启动任何核心网 (Do not start any core network)
        # - "GALAXYSPACE_CORE": 仅启动银河航天核心网 (Start GalaxySpace core network only)
        # - "PENGCHENG_CORE": 仅启动鹏城实验室核心网 (Start Pengcheng Lab core network only)
        # - "DUAL_CORE_NETWORK": 同时启动两个核心网 (Start both core networks)
        core_network_mode = "GALAXYSPACE_CORE"

        # 信关站位置配置 (Gateway Station Location Configuration)
        gateway_longitude = 120.958698    # 信关站经度 (Gateway longitude)
        gateway_latitude = 31.8877        # 信关站纬度 (Gateway latitude)
        gateway_altitude = 31.96          # 信关站海拔高度 (Gateway altitude)

        # 波位凝视信息配置 (Gaze Wave Position Configuration)
        # 格式：[beam_id, beam_type, enable, longitude, latitude, altitude]
        # Format: [beam_id, beam_type, enable, longitude, latitude, altitude]
        # 如果设置为None，将使用自动生成的默认位置
        # If set to None, auto-generated default positions will be used
        gaze_wave_positions = None

        # 示例自定义波位配置 (Example custom wave position configuration):
        gaze_wave_positions = [
            [1, 1, True, 120.0, 31.0, 7.161],    # 波位1 (Wave position 1)
            [2, 1, True, 120.1, 31.1, 7.161],    # 波位2 (Wave position 2)
            [3, 1, True, 120.2, 31.2, 7.161],    # 波位3 (Wave position 3)
            [4, 1, True, 120.3, 31.3, 7.161],    # 波位4 (Wave position 4)
            [5, 1, False, 0.0, 0.0, 0.0],        # 波位5 (禁用) (Wave position 5 - disabled)
            [6, 1, False, 0.0, 0.0, 0.0],        # 波位6 (禁用) (Wave position 6 - disabled)
            [7, 1, False, 0.0, 0.0, 0.0],        # 波位7 (禁用) (Wave position 7 - disabled)
            [8, 1, False, 0.0, 0.0, 0.0],        # 波位8 (禁用) (Wave position 8 - disabled)
        ]

        # LDPC IP测试模式配置 (LDPC IP Test Mode Configuration)
        ldpc_ip_test_mode = 0             # LDPC IP测试模式: 0-关闭, 1-普通, 2-鹏城 (LDPC IP test mode: 0-Off, 1-Normal, 2-Pengcheng)
        # Polar算法选择 (Polar Algorithm Selection)
        polar_algo_select = 0

        # StarLink频谱检测配置 (StarLink Spectrum Detection Configuration)
        starlink_signal_strength_threshold = 500  # 信号强度门限值1 (Signal strength threshold 1)
        starlink_signal_strength_threshold2 = 100 # 信号强度门限值2 (Signal strength threshold 2)

        # 导航电文配置 (Navigation Message Configuration)
        nav_message_enable = True         # 是否启用导航电文 (Enable navigation message broadcast)

        # Ka相控阵天线透传模式配置 (Ka-band Phased Array Antenna Bypass Mode Configuration)
        # TX通道到RX通道的映射 (TX channel to RX channel mapping, valid values: 1-4)
        ka_bypass_tx_ch1_to_rx = 2        # TX通道1映射到RX通道 (TX channel 1 -> RX channel)
        ka_bypass_tx_ch2_to_rx = 1        # TX通道2映射到RX通道 (TX channel 2 -> RX channel)
        ka_bypass_tx_ch3_to_rx = 1        # TX通道3映射到RX通道 (TX channel 3 -> RX channel, not actively used)
        ka_bypass_tx_ch4_to_rx = 1        # TX通道4映射到RX通道 (TX channel 4 -> RX channel, not actively used)
        # 通道工作模式 (Channel work mode): 0-正常业务模式 (normal service), 1-透传模式 (bypass mode)
        ka_bypass_ch1_mode = 1            # 通道1模式 (Channel 1 mode): bypass
        ka_bypass_ch2_mode = 1            # 通道2模式 (Channel 2 mode): bypass
        ka_bypass_ch3_mode = 0            # 通道3模式 (Channel 3 mode): normal service
        ka_bypass_ch4_mode = 0            # 通道4模式 (Channel 4 mode): normal service

        # 输出详细信息 (Verbose output)
        verbose = True                    # 是否输出详细信息 (Whether to output detailed information)

        # ========================================
        # 生成配置文件 (Generate Configuration File)
        # ========================================
        print("正在生成配置文件，使用以下参数：")
        print("Generating configuration file with the following parameters:")
        print("-" * 60)
        print(f"任务数量 (Task count): {task_count}")
        print(f"开始时间偏移 (Start time offset): {start_time_offset} 秒 (seconds)")
        print(f"任务持续时间 (Task duration): {duration_minutes} 分钟 (minutes)")
        print(f"工作模式 (Work modes): {work_modes}")
        print(f"核心网模式 (Core network mode): {core_network_mode}")
        print(f"信关站位置 (Gateway location): 经度 {gateway_longitude}°, 纬度 {gateway_latitude}°, 海拔 {gateway_altitude}m")
        print(f"LDPC IP测试模式 (LDPC IP test mode): {ldpc_ip_test_mode}")
        print(f"Polar算法选择 (Polar algorithm select): {polar_algo_select}")
        print(f"StarLink门限值 (StarLink thresholds): {starlink_signal_strength_threshold}, {starlink_signal_strength_threshold2}")
        print(f"导航电文 (Navigation message): {'启用' if nav_message_enable else '禁用'} ({'Enabled' if nav_message_enable else 'Disabled'})")
        print(f"Ka透传TX映射 (Ka bypass TX mapping): CH1->{ka_bypass_tx_ch1_to_rx}, CH2->{ka_bypass_tx_ch2_to_rx}, CH3->{ka_bypass_tx_ch3_to_rx}, CH4->{ka_bypass_tx_ch4_to_rx}")
        print(f"Ka透传通道模式 (Ka bypass channel mode): CH1={ka_bypass_ch1_mode}, CH2={ka_bypass_ch2_mode}, CH3={ka_bypass_ch3_mode}, CH4={ka_bypass_ch4_mode} (0=normal, 1=bypass)")
        print("-" * 60)
        print()

        # 调用配置生成函数 (Call configuration generation function)
        success = generate_lx10_config(
            task_count=task_count,
            start_time_offset=start_time_offset,
            duration_minutes=duration_minutes,
            work_modes=work_modes,
            core_network_mode=core_network_mode,
            gateway_longitude=gateway_longitude,
            gateway_latitude=gateway_latitude,
            gateway_altitude=gateway_altitude,
            gaze_wave_positions=gaze_wave_positions,
            ldpc_ip_test_mode=ldpc_ip_test_mode,
            polar_algo_select=polar_algo_select,
            starlink_signal_strength_threshold=starlink_signal_strength_threshold,
            starlink_signal_strength_threshold2=starlink_signal_strength_threshold2,
            nav_message_enable=nav_message_enable,
            ka_bypass_tx_ch1_to_rx=ka_bypass_tx_ch1_to_rx,
            ka_bypass_tx_ch2_to_rx=ka_bypass_tx_ch2_to_rx,
            ka_bypass_tx_ch3_to_rx=ka_bypass_tx_ch3_to_rx,
            ka_bypass_tx_ch4_to_rx=ka_bypass_tx_ch4_to_rx,
            ka_bypass_ch1_mode=ka_bypass_ch1_mode,
            ka_bypass_ch2_mode=ka_bypass_ch2_mode,
            ka_bypass_ch3_mode=ka_bypass_ch3_mode,
            ka_bypass_ch4_mode=ka_bypass_ch4_mode,
            verbose=verbose
        )

        if success:
            print("✅ 配置文件生成成功！(Configuration file generated successfully!)")
            print("📁 输出路径 (Output path): /mnt/data/xml/lx10cfg.dat")
            print()
            print("💡 提示 (Tips):")
            print("   - 如需修改配置，请编辑main()函数中的参数")
            print("   - To modify configuration, edit parameters in main() function")
            print("   - 可以使用预定义的测试场景快速配置")
            print("   - Use predefined test scenarios for quick configuration")
            return True
        else:
            print("❌ 配置文件生成失败！(Failed to generate configuration file!)")
            return False

    except KeyboardInterrupt:
        print("\n⚠️  配置生成被用户中断。(Configuration generation interrupted by user.)")
        return False
    except Exception as e:
        print(f"❌ 生成配置文件时发生错误：{e}")
        print(f"❌ Error occurred while generating configuration file: {e}")
        return False

if __name__ == "__main__":
    main()
