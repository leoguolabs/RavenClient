#!/usr/bin/env python3

import struct
import sys
from datetime import datetime, timedelta

# 北斗时间起点：2006年1月1日
BEIDOU_EPOCH = datetime(2006, 1, 1)

# The constants and binary layout below mirror P_OAM_Lx10TestCfg.h.
MAX_TASKS = 30
MAX_TASK_NAME = 32
MAX_GAZE_WAVE = 8

PLAN_HEADER_STRUCT = struct.Struct("<4s I")
TASK_BASE_STRUCT = struct.Struct(f"<{MAX_TASK_NAME}s I I I I I d d d f B")
WAVE_POSITION_STRUCT = struct.Struct("<B B B d d d")
STARLINK_STRUCT = struct.Struct("<I I")
NAV_MESSAGE_STRUCT = struct.Struct("<B")
KA_BYPASS_STRUCT = struct.Struct("<B B B B B B B B")

WAVE_POSITION_SIZE = WAVE_POSITION_STRUCT.size
GAZE_WAVE_INFO_SIZE = 1 + MAX_GAZE_WAVE * WAVE_POSITION_SIZE + 1 + 1
TASK_SIZE = (
    TASK_BASE_STRUCT.size
    + GAZE_WAVE_INFO_SIZE
    + STARLINK_STRUCT.size
    + NAV_MESSAGE_STRUCT.size
    + KA_BYPASS_STRUCT.size
)
TEST_PLAN_SIZE = PLAN_HEADER_STRUCT.size + MAX_TASKS * TASK_SIZE

# 基站工作模式枚举类型，与C头文件保持一致 (see P_OAM_Lx10TestCfg.h)
enumGnbWorkMode = {
    0x10: "REGULAR_NTN_MODE",
    0xA1: "CHANNEL_ALGORITHM_TEST_MODE",
    0xA2: "STARLINK_SPECTRUM_MODE",
    0xA3: "PENGCHENG_BASEBAND_TEST",
    0xA4: "KA_PHASED_ARRAY_TEST",
    0xB1: "TERMINAL_SIGNAL_BYPASS_MODE",
    0x100: "MULTI_MODE",
}

# 核心网启动模式枚举
enumCoreNetworkMode = {
    0x00: "NO_CORE_NETWORK",
    0x01: "GALAXYSPACE_CORE",
    0x02: "PENGCHENG_CORE",
    0x03: "DUAL_CORE_NETWORK",
}

# 波束索引常量
beamIdName = {
    1: "BEAM_ID_1",
    2: "BEAM_ID_2",
    3: "BEAM_ID_3",
}

# 波束固定使用方式
beamFixedUsage = {
    1: "NTN业务模式",
    2: "DVB馈电链路",
    3: "频谱监测模式",
}

# 波束类型
enumBeamType = {
    0: "业务模式",
    1: "波控模式",
}

# 多工作模式按位标志，与C头文件保持一致 (enumGnbWorkModeFlag)
workModeFlagByModeName = {
    "REGULAR_NTN_MODE": (1 << 0),
    "CHANNEL_ALGORITHM_TEST_MODE": (1 << 1),
    "STARLINK_SPECTRUM_MODE": (1 << 2),
    "PENGCHENG_BASEBAND_TEST": (1 << 3),
    "KA_PHASED_ARRAY_TEST": (1 << 4),
    "TERMINAL_SIGNAL_BYPASS_MODE": (1 << 5),
}

KNOWN_WORK_MODE_MASK = 0
for flag_value in workModeFlagByModeName.values():
    KNOWN_WORK_MODE_MASK |= flag_value


def beidou_time_to_utc(beidou_seconds):
    """将北斗时间（秒）转换为UTC时间"""
    return BEIDOU_EPOCH + timedelta(seconds=beidou_seconds)


def decode_work_mode_mask(work_mode_mask):
    """解码工作模式掩码，返回启用的模式列表"""
    return [
        mode_name
        for mode_name, flag_value in workModeFlagByModeName.items()
        if work_mode_mask & flag_value
    ]


def unpack_from_checked(fmt_struct, data, offset, field_name):
    """Unpack a structure and raise a clear error if the file is too short."""
    end = offset + fmt_struct.size
    if end > len(data):
        raise ValueError(
            f"{field_name} 数据不足：需要 {fmt_struct.size} 字节，"
            f"offset={offset}，文件大小={len(data)}"
        )
    return fmt_struct.unpack_from(data, offset), end


def decode_fixed_string(raw_bytes):
    """Decode fixed-length char arrays used by the LX10 config."""
    return raw_bytes.split(b"\0", 1)[0].decode("utf-8", errors="replace")


def format_work_mode_mask(work_mode_mask):
    enabled_modes = decode_work_mode_mask(work_mode_mask)
    enabled_modes_str = " | ".join(enabled_modes) if enabled_modes else "无启用模式"
    unknown_bits = work_mode_mask & ~KNOWN_WORK_MODE_MASK
    if unknown_bits:
        enabled_modes_str += f" | 未知bit=0x{unknown_bits:X}"
    return enabled_modes_str


def parse_lx10_config_text(file_path):
    """解析LX10配置文件并返回格式化文本。"""
    with open(file_path, "rb") as f:
        data = f.read()

    file_size = len(data)
    lines = [
        f"配置文件大小: {file_size} 字节",
        f"结构定义: header={PLAN_HEADER_STRUCT.size} 字节, task={TASK_SIZE} 字节, "
        f"full_plan={TEST_PLAN_SIZE} 字节",
    ]

    if file_size < PLAN_HEADER_STRUCT.size:
        raise ValueError(
            f"文件头数据不足：需要至少 {PLAN_HEADER_STRUCT.size} 字节，实际 {file_size} 字节"
        )

    (version, valid_tasks_count), offset = unpack_from_checked(
        PLAN_HEADER_STRUCT, data, 0, "TestPlanConfig_t header"
    )
    version_str = decode_fixed_string(version)
    lines.append(f"配置文件版本: {version_str}")
    lines.append(f"有效任务数: {valid_tasks_count}")

    if valid_tasks_count > MAX_TASKS:
        raise ValueError(f"有效任务数非法: {valid_tasks_count}，最大允许 {MAX_TASKS}")

    min_expected_size = PLAN_HEADER_STRUCT.size + valid_tasks_count * TASK_SIZE
    if file_size < min_expected_size:
        raise ValueError(
            f"文件长度不足：valid_tasks_count={valid_tasks_count} 至少需要 "
            f"{min_expected_size} 字节，实际 {file_size} 字节"
        )

    if file_size not in (min_expected_size, TEST_PLAN_SIZE):
        lines.append(
            f"长度提示: 当前文件不是紧凑长度({min_expected_size})，也不是完整固定数组长度({TEST_PLAN_SIZE})"
        )
    lines.append("")

    ldpc_mode_map = {0: "关闭(Off)", 1: "普通(Normal)", 2: "鹏城(Pengcheng)"}
    polar_mode_map = {0: "原算法(Original)", 1: "鹏城算法(Pengcheng)", 2: "对比模式(Comparison)"}
    ch_mode_map = {0: "正常业务(Normal)", 1: "透传(Bypass)"}

    for i in range(valid_tasks_count):
        task_start_offset = offset
        task_end_offset = task_start_offset + TASK_SIZE
        lines.append(f"===== 任务 {i + 1} =====")
        lines.append(f"任务起始偏移: {task_start_offset}")
        lines.append(f"任务长度: {TASK_SIZE} 字节")

        (
            (
                task_name,
                start_time,
                end_time,
                work_mode,
                work_mode_mask,
                core_mode,
                gateway_longitude,
                gateway_latitude,
                gateway_altitude,
                satellite_sideways_angle,
                dvb_antenna_in_use,
            ),
            offset,
        ) = unpack_from_checked(TASK_BASE_STRUCT, data, offset, "TestTaskConfig_t base")

        task_name_str = decode_fixed_string(task_name)
        start_time_utc = beidou_time_to_utc(start_time)
        end_time_utc = beidou_time_to_utc(end_time)
        work_mode_str = enumGnbWorkMode.get(work_mode, f"未知模式(0x{work_mode:X})")
        core_mode_str = enumCoreNetworkMode.get(core_mode, f"未知核心网模式(0x{core_mode:X})")

        lines.append(f"任务名称: {task_name_str}")
        lines.append(f"开始时间: {start_time} (北斗秒, UTC时间: {start_time_utc})")
        lines.append(f"结束时间: {end_time} (北斗秒, UTC时间: {end_time_utc})")
        lines.append(f"工作模式(兼容): {work_mode_str} (0x{work_mode:X})")
        lines.append(f"工作模式掩码: 0x{work_mode_mask:X} ({format_work_mode_mask(work_mode_mask)})")
        lines.append(f"核心网模式: {core_mode_str} (0x{core_mode:X})")
        lines.append(
            f"信关站位置: 经度={gateway_longitude:.6f}, "
            f"纬度={gateway_latitude:.6f}, 海拔={gateway_altitude:.3f}米"
        )
        lines.append(
            f"姿轨控载荷信息: 卫星侧摆角={satellite_sideways_angle:.2f}度, "
            f"DVB天线编号={dvb_antenna_in_use}"
        )

        (traffic_beam_num,), offset = unpack_from_checked(
            NAV_MESSAGE_STRUCT, data, offset, "GazeWaveInfoStruct.traffic_beam_num"
        )
        lines.append("")
        lines.append("波位凝视信息:")
        lines.append(f"  业务波束数量: {traffic_beam_num}")
        if traffic_beam_num > MAX_GAZE_WAVE:
            lines.append(f"  警告: 业务波束数量超过 MAX_GAZE_WAVE({MAX_GAZE_WAVE})")

        for j in range(MAX_GAZE_WAVE):
            (
                beam_id,
                beam_type,
                enable,
                wave_longitude,
                wave_latitude,
                wave_altitude,
            ), offset = unpack_from_checked(
                WAVE_POSITION_STRUCT,
                data,
                offset,
                f"GazeWaveInfoStruct.wave_info[{j}]",
            )
            enable_str = "启用" if enable else "禁用"
            beam_type_str = enumBeamType.get(beam_type, f"未知类型({beam_type})")
            beam_id_str = beamIdName.get(beam_id, f"未知波束ID({beam_id})")
            fixed_usage = beamFixedUsage.get(beam_id, "未定义固定用途")
            lines.append(
                f"  波位 {j + 1}: beam_id={beam_id_str}, 固定用途={fixed_usage}, "
                f"beam_type={beam_type_str} ({beam_type}), enable={enable_str}, "
                f"经度={wave_longitude:.6f}, 纬度={wave_latitude:.6f}, "
                f"海拔={wave_altitude:.3f}米"
            )

        (ldpc_ip_test_mode,), offset = unpack_from_checked(
            NAV_MESSAGE_STRUCT, data, offset, "GazeWaveInfoStruct.ldpc_ip_test_mode"
        )
        lines.append("")
        lines.append(
            f"LDPC IP测试模式: {ldpc_mode_map.get(ldpc_ip_test_mode, f'未知({ldpc_ip_test_mode})')}"
        )

        (polar_algo_select,), offset = unpack_from_checked(
            NAV_MESSAGE_STRUCT, data, offset, "GazeWaveInfoStruct.polar_algo_select"
        )
        lines.append(
            f"Polar算法选择: {polar_mode_map.get(polar_algo_select, f'未知({polar_algo_select})')}"
        )

        (starlink_threshold1, starlink_threshold2), offset = unpack_from_checked(
            STARLINK_STRUCT, data, offset, "StarLinkSpectrumDetectionStruct"
        )
        lines.append("")
        lines.append("StarLink频谱检测参数:")
        lines.append(f"  信号强度门限值1: {starlink_threshold1}")
        lines.append(f"  信号强度门限值2: {starlink_threshold2}")

        (nav_message_enable,), offset = unpack_from_checked(
            NAV_MESSAGE_STRUCT, data, offset, "TestTaskConfig_t.nav_message_enable"
        )
        nav_msg_status = "开启" if nav_message_enable else "关闭"
        lines.append("")
        lines.append(f"导航电文广播: {nav_msg_status} ({nav_message_enable})")

        (
            tx_ch1,
            tx_ch2,
            tx_ch3,
            tx_ch4,
            ch1_mode,
            ch2_mode,
            ch3_mode,
            ch4_mode,
        ), offset = unpack_from_checked(KA_BYPASS_STRUCT, data, offset, "KaBypassModeConfig")
        lines.append("")
        lines.append("Ka相控阵天线透传配置:")
        lines.append(f"  TX通道映射: CH1->{tx_ch1}, CH2->{tx_ch2}, CH3->{tx_ch3}, CH4->{tx_ch4}")
        lines.append(f"  通道1模式: {ch_mode_map.get(ch1_mode, f'未知({ch1_mode})')}")
        lines.append(f"  通道2模式: {ch_mode_map.get(ch2_mode, f'未知({ch2_mode})')}")
        lines.append(f"  通道3模式: {ch_mode_map.get(ch3_mode, f'未知({ch3_mode})')}")
        lines.append(f"  通道4模式: {ch_mode_map.get(ch4_mode, f'未知({ch4_mode})')}")

        if offset != task_end_offset:
            raise ValueError(
                f"任务 {i + 1} 解析长度异常：期望结束偏移 {task_end_offset}，实际 {offset}"
            )
        lines.append("")

    trailing_bytes = file_size - offset
    if trailing_bytes:
        lines.append(f"未解析尾部字节: {trailing_bytes}")
        if file_size == TEST_PLAN_SIZE:
            lines.append("尾部对应 TestPlanConfig_t.tasks 固定数组中未使用的任务槽位。")

    return "\n".join(lines)


def parse_lx10_config(file_path):
    """解析LX10配置文件并打印结果。"""
    print(parse_lx10_config_text(file_path))


def get_lx10_config_info(file_path="/mnt/data/xml/lx10cfg.dat"):
    """
    Parse LX10 configuration file and return formatted content as string.

    Args:
        file_path (str): Path to the LX10 configuration file (default: "/mnt/data/xml/lx10cfg.dat")

    Returns:
        str: Formatted configuration content string, or error message if parsing fails
    """
    try:
        return parse_lx10_config_text(file_path)
    except FileNotFoundError:
        return f"错误: 配置文件未找到: {file_path}"
    except Exception as e:
        return f"解析配置文件时出错: {e}"


def main():
    if len(sys.argv) < 2:
        print("用法: python3 lx10cfg_verify.py <配置文件路径>")
        print("示例: python3 lx10cfg_verify.py /mnt/data/xml/lx10cfg.dat")
        return

    file_path = sys.argv[1]
    try:
        parse_lx10_config(file_path)
    except Exception as e:
        print(f"解析配置文件时出错: {e}")


if __name__ == "__main__":
    main()
