#!/usr/bin/env python3
"""
LX10 multi-task configuration generator (UTC-friendly)

Why this file exists
--------------------
- `lx10cfg_generator_custom_start.py` only emits a single task.
- The on-orbit config struct (`P_OAM_Lx10TestCfg.h`) allows up to 30 tasks.
- This helper lets you describe many tasks in a compact JSON plan, reusing
  defaults and overriding only what differs per task.

Key features
------------
- Up to 30 tasks, each with its own start/end, work modes, core-mode, beams, etc.
- Accepts absolute UTC timestamps or offsets; can auto-chain tasks with a gap.
- Per-task overrides inherit from a shared `defaults` block to avoid repetition.
- Output remains wire-compatible with the C structs (little-endian, packed).

Quick start (CLI)
-----------------
1) Save a plan file (JSON) like this:
   {
     "output_path": "/mnt/data/xml/lx10cfg.dat",
     "base_start_utc": "2025-05-15 12:00:00",
     "chain_gap_minutes": 10,
     "defaults": { "duration_minutes": 20, "work_modes": ["REGULAR_NTN_MODE"] },
     "tasks": [
       { "task_name": "A1", "start_offset_minutes": 0,  "work_modes": ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"] },
       { "task_name": "A2", "duration_minutes": 15 },  # start auto-chains +10 min gap
       { "task_name": "A3", "start_time_utc": "2025-05-15 13:10:00", "core_network_mode": "DUAL_CORE_NETWORK" }
     ]
   }
2) Run: `python3 lx10cfg_generator_custom_multi.py --plan your_plan.json --verbose`
3) Check the generated file path in output.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import lx10cfg_generator as base
from .lx10cfg_generator_custom_start import (
    CustomGazeWaveInfo,
    utc_to_beidou_seconds,
    validate_utc_time_format,
)

# C-side limit (see P_OAM_Lx10TestCfg.h)
MAX_TASKS = 30

# Shared defaults; per-task specs can override any of these.
DEFAULT_TASK_TEMPLATE: Dict[str, Any] = {
    "task_name": None,
    "start_time_utc": None,        # Absolute UTC timestamp (preferred)
    "start_offset_minutes": None,  # Minutes offset from base_start_utc
    "end_time_utc": None,          # Optional absolute end time
    "end_offset_minutes": None,    # Optional minutes offset from start
    "duration_minutes": 10,
    "work_modes": ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"],
    "core_network_mode": "GALAXYSPACE_CORE",
    "gateway_longitude": 120.958698,
    "gateway_latitude": 31.8877,
    "gateway_altitude": 31.96,
    "satellite_sideways_angle": 180.1,
    "dvb_antenna_in_use": 1,
    "gaze_wave_positions": None,
    "ldpc_ip_test_mode": 0,
    "polar_algo_select": 0,
    "starlink_signal_strength_threshold": 0,
    "starlink_signal_strength_threshold2": 100,
    "nav_message_enable": True,
}


def _now_beidou_seconds() -> int:
    """Convenience helper for current Beidou seconds."""
    return int((datetime.utcnow() - base.BEIDOU_EPOCH).total_seconds())


def _merge_task_spec(raw_spec: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    """Apply default values to a task spec and return a new dict."""
    merged = dict(DEFAULT_TASK_TEMPLATE)
    merged.update(defaults or {})
    merged.update(raw_spec or {})
    return merged


def _resolve_time_window(
    spec: Dict[str, Any],
    *,
    index: int,
    base_start_beidou: int,
    prev_end_beidou: Optional[int],
    auto_chain: bool,
    chain_gap_seconds: int,
) -> Tuple[int, int]:
    """
    Determine start/end (BeiDou seconds) for a task.

    Priority:
    1) start_time_utc
    2) start_offset_minutes (from base_start_beidou)
    3) auto_chain from previous end + gap
    4) fallback: base_start_beidou + index * (duration + gap)
    """
    duration_minutes = spec.get("duration_minutes")
    if duration_minutes is None or duration_minutes <= 0:
        raise ValueError(f"Task {index+1}: duration_minutes must be > 0")

    if spec.get("start_time_utc"):
        start_beidou = utc_to_beidou_seconds(spec["start_time_utc"])
    elif spec.get("start_offset_minutes") is not None:
        start_beidou = base_start_beidou + int(float(spec["start_offset_minutes"]) * 60)
    elif auto_chain and prev_end_beidou is not None:
        start_beidou = prev_end_beidou + chain_gap_seconds
    else:
        # Deterministic spacing when nothing else is provided.
        start_beidou = base_start_beidou + index * (int(duration_minutes * 60) + chain_gap_seconds)

    if spec.get("end_time_utc"):
        end_beidou = utc_to_beidou_seconds(spec["end_time_utc"])
    elif spec.get("end_offset_minutes") is not None:
        end_beidou = start_beidou + int(float(spec["end_offset_minutes"]) * 60)
    else:
        end_beidou = start_beidou + int(duration_minutes * 60)

    if end_beidou <= start_beidou:
        raise ValueError(f"Task {index+1}: end time must be after start time")

    return start_beidou, end_beidou


def _normalize_work_modes(modes: List[str], verbose: bool) -> List[str]:
    """Drop unknown work mode strings, warn when needed."""
    if not isinstance(modes, list):
        raise ValueError("work_modes must be a list of mode names")
    valid = []
    for mode in modes:
        if mode in base.workModeFlagByModeName:
            valid.append(mode)
        elif verbose:
            print(f"[warn] Unknown work mode '{mode}' skipped")
    if not valid:
        # Keep at least one valid mode for packing.
        valid.append("REGULAR_NTN_MODE")
    return valid


def _build_task(
    spec: Dict[str, Any],
    *,
    index: int,
    base_start_beidou: int,
    prev_end_beidou: Optional[int],
    auto_chain: bool,
    chain_gap_seconds: int,
    verbose: bool,
) -> Tuple[base.TestTaskConfig, int]:
    """Create a populated TestTaskConfig and return it with its end time."""
    start_beidou, end_beidou = _resolve_time_window(
        spec,
        index=index,
        base_start_beidou=base_start_beidou,
        prev_end_beidou=prev_end_beidou,
        auto_chain=auto_chain,
        chain_gap_seconds=chain_gap_seconds,
    )

    task = base.TestTaskConfig(index, beidou_time_seconds=start_beidou)
    task.task_name = ((spec.get("task_name") or f"Task{index+1}")[: base.MAX_TASK_NAME]).ljust(
        base.MAX_TASK_NAME, "\0"
    )
    task.start_time = start_beidou
    task.end_time = end_beidou
    task.core_mode = base.enumCoreNetworkMode.get(
        spec.get("core_network_mode"), base.enumCoreNetworkMode["GALAXYSPACE_CORE"]
    )
    task.gateway_longitude = float(spec.get("gateway_longitude", task.gateway_longitude))
    task.gateway_latitude = float(spec.get("gateway_latitude", task.gateway_latitude))
    task.gateway_altitude = float(spec.get("gateway_altitude", task.gateway_altitude))
    task.satellite_sideways_angle = float(spec.get("satellite_sideways_angle", task.satellite_sideways_angle))
    task.dvb_antenna_in_use = int(spec.get("dvb_antenna_in_use", task.dvb_antenna_in_use))
    task.gaze_wave_info = CustomGazeWaveInfo(
        custom_positions=spec.get("gaze_wave_positions"),
        ldpc_ip_test_mode=int(spec.get("ldpc_ip_test_mode", 0)),
        polar_algo_select=int(spec.get("polar_algo_select", 0)),
        verbose=verbose,
    )
    task.starlink_signal_strength_threshold = int(spec.get("starlink_signal_strength_threshold", 0))
    task.starlink_signal_strength_threshold2 = int(spec.get("starlink_signal_strength_threshold2", 0))
    task.nav_message_enable = 1 if spec.get("nav_message_enable", True) else 0

    # Work mode handling
    normalized_modes = _normalize_work_modes(spec.get("work_modes", []), verbose)
    task.work_mode_mask = 0
    for mode in normalized_modes:
        task.work_mode_mask |= base.workModeFlagByModeName[mode]
    enabled_bits = bin(task.work_mode_mask).count("1")
    if enabled_bits > 1:
        task.work_mode = base.enumGnbWorkMode["MULTI_MODE"]
    elif enabled_bits == 1 and normalized_modes[0] in base.enumGnbWorkMode:
        task.work_mode = base.enumGnbWorkMode[normalized_modes[0]]
    else:
        task.work_mode = base.enumGnbWorkMode["REGULAR_NTN_MODE"]

    return task, end_beidou


def generate_lx10_config_custom_multi(
    *,
    output_path: str = "/mnt/data/xml/lx10cfg.dat",
    tasks: List[Dict[str, Any]],
    defaults: Optional[Dict[str, Any]] = None,
    base_start_utc: Optional[str] = None,
    auto_chain: bool = True,
    chain_gap_minutes: float = 0,
    verbose: bool = False,
) -> str:
    """
    Generate a multi-task LX10 configuration file.

    Args:
        output_path: Where to write the binary config.
        tasks: List of per-task dictionaries (max 30).
        defaults: Dict of default values applied to every task before overrides.
        base_start_utc: UTC reference used for offsets/auto-chaining; defaults to now.
        auto_chain: If True, tasks missing start times chain after the previous task.
        chain_gap_minutes: Gap between chained tasks.
        verbose: Print debug details.

    Returns:
        output_path (string)
    """
    if not tasks or not isinstance(tasks, list):
        raise ValueError("tasks must be a non-empty list")
    if len(tasks) > MAX_TASKS:
        raise ValueError(f"At most {MAX_TASKS} tasks are allowed (got {len(tasks)})")

    chain_gap_seconds = int(chain_gap_minutes * 60)
    base_start_beidou = (
        utc_to_beidou_seconds(base_start_utc) if base_start_utc else _now_beidou_seconds()
    )

    task_objects: List[base.TestTaskConfig] = []
    prev_end: Optional[int] = None

    for idx, raw_spec in enumerate(tasks):
        merged_spec = _merge_task_spec(raw_spec, defaults or {})
        task_obj, prev_end = _build_task(
            merged_spec,
            index=idx,
            base_start_beidou=base_start_beidou,
            prev_end_beidou=prev_end,
            auto_chain=auto_chain,
            chain_gap_seconds=chain_gap_seconds,
            verbose=verbose,
        )
        task_objects.append(task_obj)

    plan = base.TestPlanConfig()
    plan.valid_tasks_count = len(task_objects)
    plan.tasks = task_objects
    packed = plan.pack()

    out_dir = os.path.dirname(output_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    with open(output_path, "wb") as fh:
        fh.write(packed)

    if verbose:
        print(f"[ok] wrote {output_path} ({len(packed)} bytes)")
        print(f"[ok] tasks: {plan.valid_tasks_count}, gap(min): {chain_gap_minutes}, auto_chain={auto_chain}")
    return output_path


def _load_plan_file(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _sample_plan() -> Dict[str, Any]:
    """Minimal 3-task example."""
    return {
        "output_path": "/mnt/data/xml/lx10cfg.dat",
        "base_start_utc": "2025-05-15 12:00:00",
        "chain_gap_minutes": 10,
        "defaults": {"duration_minutes": 20, "work_modes": ["REGULAR_NTN_MODE"]},
        "tasks": [
            {"task_name": "Task-NTN+SL", "work_modes": ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"]},
            {"task_name": "Task-Pengcheng", "work_modes": ["PENGCHENG_BASEBAND_TEST"], "duration_minutes": 15},
            {"task_name": "Task-DualCore", "core_network_mode": "DUAL_CORE_NETWORK", "start_offset_minutes": 90},
        ],
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate LX10 multi-task config (up to 30 tasks).")
    parser.add_argument("--plan", help="Path to JSON plan file describing defaults and tasks.")
    parser.add_argument("--output", help="Override output_path in plan.")
    parser.add_argument("--base-start-utc", help="Override base_start_utc (UTC 'YYYY-MM-DD HH:MM:SS').")
    parser.add_argument("--chain-gap-minutes", type=float, help="Gap minutes when auto-chaining tasks.")
    parser.add_argument("--no-auto-chain", action="store_true", help="Disable auto-chaining for missing start times.")
    parser.add_argument("--print-sample", action="store_true", help="Print a sample plan JSON and exit.")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logs.")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()

    if args.print_sample:
        print(json.dumps(_sample_plan(), indent=2, ensure_ascii=False))
        return 0

    plan_data = _sample_plan() if not args.plan else _load_plan_file(args.plan)

    if args.output:
        plan_data["output_path"] = args.output
    if args.base_start_utc:
        plan_data["base_start_utc"] = args.base_start_utc
    if args.chain_gap_minutes is not None:
        plan_data["chain_gap_minutes"] = args.chain_gap_minutes
    if args.no_auto_chain:
        plan_data["auto_chain"] = False

    output_path = plan_data.get("output_path", "/mnt/data/xml/lx10cfg.dat")
    tasks = plan_data.get("tasks", [])
    defaults = plan_data.get("defaults", {})
    base_start_utc = plan_data.get("base_start_utc")
    auto_chain = plan_data.get("auto_chain", True)
    chain_gap_minutes = plan_data.get("chain_gap_minutes", 0)

    try:
        generate_lx10_config_custom_multi(
            output_path=output_path,
            tasks=tasks,
            defaults=defaults,
            base_start_utc=base_start_utc,
            auto_chain=auto_chain,
            chain_gap_minutes=chain_gap_minutes,
            verbose=args.verbose,
        )
    except Exception as exc:  # noqa: BLE001
        if args.verbose:
            print(f"[error] generation failed: {exc}")
        else:
            print(f"generation failed: {exc}")
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
