#!/usr/bin/env python3
"""
Task Controller for Satellite MCP Server

This module provides a centralized task management system for controlling
background tasks like periodic ephemeris and quaternion data transmission.
"""

import asyncio
import threading
import time
import logging
import math
import os
import glob
import json
from typing import Dict, Any, Optional, Callable
from enum import Enum
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# Import satellite tools
from . import ephemeris, quaternion, tod_broadcast, navigation
from .runtime_settings import data_path

logger = logging.getLogger(__name__)

def _ephemeris_target():
    # The sample files store UTC timestamps without a timezone suffix.
    return (datetime.now(timezone.utc) + timedelta(seconds=3)).replace(tzinfo=None, microsecond=0)


class TaskStatus(Enum):
    """Task status enumeration"""
    STOPPED = "stopped"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"

@dataclass
class TaskInfo:
    """Task information structure"""
    task_id: str
    task_type: str
    status: TaskStatus
    start_time: Optional[datetime]
    error_message: Optional[str]
    parameters: Dict[str, Any]
    thread: Optional[threading.Thread]
    stop_event: Optional[threading.Event]

class TaskController:
    """
    Central controller for managing background satellite communication tasks
    """

    def __init__(self):
        self.tasks: Dict[str, TaskInfo] = {}
        self.lock = threading.Lock()
        self.scheduled_tasks: Dict[str, Dict[str, Any]] = {}  # Store scheduled task info
        self.scheduler_thread: Optional[threading.Thread] = None
        self.scheduler_stop_event = threading.Event()
        self.scheduler_running = False
        self.preloaded_excel_records: Optional[list] = None
        self.preloaded_semi_major_map_by_sec: Optional[Dict[datetime, dict]] = None
        self.preloaded_txt_records: Optional[list] = None
        self._ephemeris_data_ready = threading.Event()
        self._ephemeris_data_ready.set()
        self._last_list_tasks_log_time = 0.0  # Track last time we logged list_tasks INFO messages
        # Cached config-driven TOD start time (seconds since epoch) if available
        self._tod_fixed_start_seconds: Optional[int] = None
        self._start_scheduler()

    def preload_simulation_data_in_background(self):
        def preload():
            try:
                self.preload_simulation_data()
            finally:
                self._ephemeris_data_ready.set()

        self._ephemeris_data_ready.clear()
        threading.Thread(target=preload, name="EphemerisPreload", daemon=True).start()

    def preload_simulation_data(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "excel_records_count": 0,
            "txt_records_count": 0,
            "semi_major_map_count": 0,
            "source_paths": []
        }
        try:

            excel_dir = data_path('ftp_data', 'ephemeris_sim_data')
            excel_records = None
            semi_major_map_by_sec = None
            if os.path.isdir(excel_dir):
                xlsx_files = sorted(
                    glob.glob(os.path.join(excel_dir, '*.xlsx')),
                    key=lambda p: os.path.getmtime(p),
                    reverse=True
                )
            else:
                xlsx_files = []
            if xlsx_files:
                latest_file = xlsx_files[0]
                result["source_paths"].append(latest_file)
                try:
                    import pandas as pd  # type: ignore
                except Exception:
                    pd = None  # type: ignore
                if pd is not None:
                    try:
                        xls = pd.ExcelFile(latest_file)
                        def _find_sheet(candidates):
                            lower_to_name = {name.lower(): name for name in xls.sheet_names}
                            for cand in candidates:
                                for k, v in lower_to_name.items():
                                    if cand in k:
                                        return v
                            return None
                        ecef_sheet = _find_sheet(['ecef_rv', 'ecef_r', 'ecef'])
                        if ecef_sheet:
                            df = pd.read_excel(xls, sheet_name=ecef_sheet)
                            def _find_col(df_in, candidates):
                                cols = list(df_in.columns)
                                lower_map = {str(c).strip().lower(): c for c in cols}
                                for cand in candidates:
                                    if cand in lower_map:
                                        return lower_map[cand]
                                for cand in candidates:
                                    for lc, orig in lower_map.items():
                                        if cand in lc:
                                            return orig
                                return None
                            time_col = _find_col(df, ['time (yyyy:mm:dd)', 'time'])
                            x_col = _find_col(df, ['x (km)', 'x'])
                            y_col = _find_col(df, ['y (km)', 'y'])
                            z_col = _find_col(df, ['z (km)', 'z'])
                            vx_col = _find_col(df, ['derivative x', 'vx', 'xdot', 'x dot'])
                            vy_col = _find_col(df, ['derivative y', 'vy', 'ydot', 'y dot'])
                            vz_col = _find_col(df, ['derivative z', 'vz', 'zdot', 'z dot'])
                            if time_col and x_col and y_col and z_col and vx_col and vy_col and vz_col:
                                def _parse_time(s):
                                    try:
                                        return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S.%f')
                                    except Exception:
                                        try:
                                            return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S')
                                        except Exception:
                                            return None
                                times = df[time_col].apply(_parse_time)
                                df = df.assign(_ts=times)
                                df = df.dropna(subset=['_ts'])
                                if not df.empty:
                                    df['_ts_floor'] = df['_ts'].dt.floor('s')
                                    df_sec = df.sort_values('_ts').groupby('_ts_floor', as_index=False).first()
                                    def _to_int_pos_km(v):
                                        try:
                                            return int(round((float(v) * 1000.0) / 1.3))
                                        except Exception:
                                            return None
                                    def _to_int_vel_kmps(v):
                                        try:
                                            return int(round((float(v) * 1000.0) / 0.06))
                                        except Exception:
                                            return None
                                    recs = []
                                    for _, r in df_sec.iterrows():
                                        px = _to_int_pos_km(r[x_col])
                                        py = _to_int_pos_km(r[y_col])
                                        pz = _to_int_pos_km(r[z_col])
                                        vx = _to_int_vel_kmps(r[vx_col])
                                        vy = _to_int_vel_kmps(r[vy_col])
                                        vz = _to_int_vel_kmps(r[vz_col])
                                        if None not in (px, py, pz, vx, vy, vz):
                                            recs.append({
                                                'ts': r['_ts_floor'],
                                                'position_x': px,
                                                'position_y': py,
                                                'position_z': pz,
                                                'speed_x': vx,
                                                'speed_y': vy,
                                                'speed_z': vz,
                                            })
                                    if recs:
                                        excel_records = recs
                        eci_sheet = _find_sheet(['eci_六根数', 'eci', '六根'])
                        if eci_sheet:
                            df2 = pd.read_excel(xls, sheet_name=eci_sheet)
                            def _find_col2(df_in, candidates):
                                cols = list(df_in.columns)
                                lower_map = {str(c).strip().lower(): c for c in cols}
                                for cand in candidates:
                                    if cand in lower_map:
                                        return lower_map[cand]
                                for cand in candidates:
                                    for lc, orig in lower_map.items():
                                        if cand in lc:
                                            return orig
                                return None
                            time_col2 = _find_col2(df2, ['time (yyyy:mm:dd)', 'time'])
                            sma_col = _find_col2(df2, ['semi-major axis (km)', 'semi-major axis', 'semi major'])
                            ecc_col = _find_col2(df2, ['eccentricity', 'ecc'])
                            inc_col = _find_col2(df2, ['inclination (rad)', 'inclination', 'incl'])
                            raan_col = _find_col2(df2, ['raan (rad)', 'raan'])
                            perigee_col = _find_col2(df2, ['arg of perigee (rad)', 'arg of perigee', 'argument of perigee', 'periapsis', 'perigee'])
                            anom_col = _find_col2(df2, ['true anomaly (rad)', 'true anomaly', 'mean anomaly (rad)', 'mean anomaly', 'anomaly'])
                            logger.info(
                                f"Preload ECI columns detected - time: {time_col2}, sma: {sma_col}, "
                                f"ecc: {ecc_col}, inc: {inc_col}, raan: {raan_col}, "
                                f"perigee: {perigee_col}, anomaly: {anom_col}"
                            )
                            if time_col2 and sma_col:
                                def _parse_time2(s):
                                    try:
                                        return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S.%f')
                                    except Exception:
                                        try:
                                            return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S')
                                        except Exception:
                                            return None
                                df2 = df2.assign(_ts=df2[time_col2].apply(_parse_time2))
                                df2 = df2.dropna(subset=['_ts'])
                                if not df2.empty:
                                    df2['_ts_floor'] = df2['_ts'].dt.floor('s')
                                    df2_sec = df2.sort_values('_ts').groupby('_ts_floor', as_index=False).first()
                                    sec_map = {}
                                    _preload_eci_first = True
                                    for _, r2 in df2_sec.iterrows():
                                        try:
                                            actual_meters = float(r2[sma_col]) * 1000.0
                                            field_value = (actual_meters - 6_500_000.0) / 4.249e-3
                                            n = int(round(field_value))
                                            if n < 0:
                                                n = 0
                                            if n >= (1 << 40):
                                                n = (1 << 40) - 1
                                            orbital_record: dict = {
                                                'semi_major_5bytes': n.to_bytes(5, 'big', signed=False)
                                            }
                                            ecc_val = 0.0
                                            if ecc_col:
                                                ecc_val = float(r2[ecc_col])
                                                # 3GPP: actual = field * 1.431e-8 (unsigned)
                                                orbital_record['eccentricity'] = max(0, int(round(ecc_val / 1.431e-8)))
                                            if inc_col:
                                                inc_rad = float(r2[inc_col])
                                                # 3GPP signed encoding:
                                                #   positive field: actual = field * 2.341e-8
                                                #   negative field: actual = field * 2.341e-8 + pi
                                                if inc_rad < math.pi / 2.0:
                                                    orbital_record['inclination'] = int(round(inc_rad / 2.341e-8))
                                                else:
                                                    orbital_record['inclination'] = int(round((inc_rad - math.pi) / 2.341e-8))
                                            if raan_col:
                                                raan_rad = float(r2[raan_col])
                                                # 3GPP: actual = field * 2.341e-8 (unsigned)
                                                orbital_record['ascending_longitude'] = max(0, int(round(raan_rad / 2.341e-8)))
                                            if perigee_col:
                                                perigee_rad = float(r2[perigee_col])
                                                # 3GPP: actual = field * 2.341e-8 (unsigned)
                                                orbital_record['perigee_argument'] = max(0, int(round(perigee_rad / 2.341e-8)))
                                            if anom_col:
                                                # Excel has True Anomaly; convert to Mean Anomaly
                                                # For circular orbits (e≈0): Mean Anomaly = True Anomaly
                                                true_anom_rad = float(r2[anom_col])
                                                if ecc_val < 1e-10:
                                                    mean_anom_rad = true_anom_rad
                                                else:
                                                    E = 2.0 * math.atan2(
                                                        math.sqrt(1.0 - ecc_val) * math.sin(true_anom_rad / 2.0),
                                                        math.sqrt(1.0 + ecc_val) * math.cos(true_anom_rad / 2.0)
                                                    )
                                                    mean_anom_rad = E - ecc_val * math.sin(E)
                                                # 3GPP: actual = field * 2.341e-8 (unsigned)
                                                orbital_record['mean_anomaly'] = max(0, int(round(mean_anom_rad / 2.341e-8)))
                                            if _preload_eci_first:
                                                logger.info(
                                                    f"Preload ECI first record @ {r2['_ts_floor']}: "
                                                    f"sma {float(r2[sma_col]):.3f}km -> 3GPP field {n} "
                                                    f"(hex: {n.to_bytes(5, 'big', signed=False).hex().upper()})"
                                                )
                                                if 'eccentricity' in orbital_record:
                                                    logger.info(f"  eccentricity: {ecc_val:.8f} -> field {orbital_record['eccentricity']} (÷1.431e-8)")
                                                if 'inclination' in orbital_record:
                                                    _enc = "÷2.341e-8" if inc_rad >= 0 else "(−π)÷2.341e-8"
                                                    logger.info(f"  inclination: {inc_rad:.6f} rad -> field {orbital_record['inclination']} ({_enc})")
                                                if 'ascending_longitude' in orbital_record:
                                                    logger.info(f"  ascending_longitude (RAAN): {raan_rad:.6f} rad -> field {orbital_record['ascending_longitude']} (÷2.341e-8)")
                                                if 'perigee_argument' in orbital_record:
                                                    logger.info(f"  perigee_argument: {perigee_rad:.6f} rad -> field {orbital_record['perigee_argument']} (÷2.341e-8)")
                                                if 'mean_anomaly' in orbital_record:
                                                    logger.info(
                                                        f"  mean_anomaly (true_anom={true_anom_rad:.6f} rad"
                                                        + (f", e={ecc_val:.8f}, via Kepler E={E:.6f} rad" if ecc_val >= 1e-10 else ", e≈0 direct")
                                                        + f"): {mean_anom_rad:.6f} rad -> field {orbital_record['mean_anomaly']} (÷2.341e-8)"
                                                    )
                                                _preload_eci_first = False
                                            sec_map[r2['_ts_floor']] = orbital_record
                                        except Exception:
                                            continue
                                    if sec_map:
                                        semi_major_map_by_sec = sec_map
                                        logger.info(
                                            f"Preload ECI orbital elements map: {len(sec_map)} entries, "
                                            f"fields per record: {list(next(iter(sec_map.values())).keys())}"
                                        )
                    except Exception as e:
                        logger.warning(f"Failed parsing Excel ephemeris data in preload: {e}")
            txt_records = None
            if not excel_records:
                txt_dirs = [
                    data_path('ftp_data', 'ephemeris_sim_data')
                ]
                for txt_dir in txt_dirs:
                    if os.path.isdir(txt_dir):
                        orbit_files = sorted(
                            glob.glob(os.path.join(txt_dir, '*Classical Orbit Elements*.txt')),
                            key=lambda p: os.path.getmtime(p),
                            reverse=True
                        )
                        position_files = sorted(
                            glob.glob(os.path.join(txt_dir, '*Position Velocity*.txt')),
                            key=lambda p: os.path.getmtime(p),
                            reverse=True
                        )
                        if orbit_files and position_files:
                            orbit_file = orbit_files[0]
                            position_file = position_files[0]
                            result["source_paths"].extend([orbit_file, position_file])
                            txt_records = self._parse_txt_ephemeris_files(orbit_file, position_file)
                            if txt_records:
                                break
            with self.lock:
                self.preloaded_excel_records = excel_records
                self.preloaded_semi_major_map_by_sec = semi_major_map_by_sec
                self.preloaded_txt_records = txt_records
            result["excel_records_count"] = len(excel_records) if excel_records else 0
            result["txt_records_count"] = len(txt_records) if txt_records else 0
            result["semi_major_map_count"] = len(semi_major_map_by_sec) if semi_major_map_by_sec else 0
            if result["excel_records_count"] > 0:
                logger.info(f"Preloaded Excel ephemeris records: {result['excel_records_count']}")
            if result["semi_major_map_count"] > 0:
                logger.info(f"Preloaded semi_major_map entries: {result['semi_major_map_count']}")
            if result["txt_records_count"] > 0:
                logger.info(f"Preloaded TXT ephemeris records: {result['txt_records_count']}")
            if result["excel_records_count"] == 0 and result["txt_records_count"] == 0:
                logger.info("No simulation ephemeris files found during preload")
            return result
        except Exception as e:
            logger.warning(f"Error during preload_simulation_data: {e}")
            return result

    def _load_default_parameters_from_config(self, task_id: str) -> Optional[Dict[str, Any]]:
        """
        Load default parameters for a task from mcp_config.json

        Args:
            task_id: Task identifier to look up in config

        Returns:
            Dict of default parameters or None if not found
        """
        try:
            config_path = data_path('config', 'mcp_config.json')

            if not os.path.exists(config_path):
                logger.debug(f"Config file not found: {config_path}")
                return None

            with open(config_path, 'r') as f:
                config = json.load(f)

            auto_start_tasks = config.get('auto_start_tasks', {})
            task_config = auto_start_tasks.get(task_id)

            if task_config and task_config.get('enabled', False):
                default_params = task_config.get('parameters', {})
                logger.info(f"Loaded default parameters from config for task {task_id}")
                return default_params.copy()
            else:
                logger.debug(f"No default config found for task {task_id}")
                return None

        except Exception as e:
            logger.warning(f"Failed to load default parameters for task {task_id}: {e}")
            return None

    def _load_tod_fixed_start_seconds(self) -> Optional[int]:
        """
        Load fixed TOD start time (seconds since epoch) from mcp_config.json
        """
        try:
            # Use cached value if already loaded
            if self._tod_fixed_start_seconds is not None:
                return self._tod_fixed_start_seconds

            config_path = data_path('config', 'mcp_config.json')

            if not os.path.exists(config_path):
                logger.debug(f"TOD config file not found: {config_path}")
                return None

            with open(config_path, 'r') as f:
                config = json.load(f)

            tod_cfg = config.get('tod_broadcast_settings', {})
            fixed_time_str = tod_cfg.get('fixed_start_time')
            if not fixed_time_str:
                return None

            try:
                fixed_dt = datetime.fromisoformat(fixed_time_str)
                if fixed_dt.tzinfo is None:
                    fixed_dt = fixed_dt.replace(tzinfo=timezone.utc)
                self._tod_fixed_start_seconds = int(fixed_dt.timestamp())
                logger.info(f"Loaded fixed TOD start time from config: {fixed_time_str} -> {self._tod_fixed_start_seconds}")
                return self._tod_fixed_start_seconds
            except Exception as parse_err:
                logger.error(f"Failed to parse tod_broadcast_settings.fixed_start_time '{fixed_time_str}': {parse_err}")
                return None
        except Exception as e:
            logger.warning(f"Failed to load TOD fixed start time: {e}")
            return None

    def create_task(self, task_id: str, task_type: str, parameters: Dict[str, Any], *, replace_stopped=False) -> bool:
        """
        Create a new background task

        Args:
            task_id: Unique identifier for the task
            task_type: Type of task (ephemeris, quaternion, tod_broadcast)
            parameters: Task parameters

        Returns:
            bool: True if task created successfully
        """
        with self.lock:
            existing = self.tasks.get(task_id)
            if existing and (not replace_stopped or task_id in self.scheduled_tasks
                             or (existing.thread and existing.thread.is_alive())):
                logger.warning(f"Task {task_id} already exists")
                return False

            # Create task info
            task_info = TaskInfo(
                task_id=task_id,
                task_type=task_type,
                status=TaskStatus.STOPPED,
                start_time=None,
                error_message=None,
                parameters=parameters,
                thread=None,
                stop_event=threading.Event()
            )

            self.tasks[task_id] = task_info
            logger.info(f"Created task {task_id} of type {task_type}")
            return True

    def start_task(self, task_id: str, *, replay: bool = False) -> bool:
        """
        Start a background task

        Dynamically loads default parameters from mcp_config.json and merges them
        with existing task parameters. User-provided parameters take precedence.

        Args:
            task_id: Task identifier

        Returns:
            bool: True if task started successfully
        """
        with self.lock:
            if task_id not in self.tasks:
                logger.error(f"Task {task_id} not found")
                return False

            task_info = self.tasks[task_id]

            if task_info.thread and task_info.thread.is_alive():
                logger.warning(f"Task {task_id} is already running or stopping")
                return False

            # Load default parameters from config file and merge with existing parameters
            # User-provided parameters (task_info.parameters) take precedence over defaults
            default_params = self._load_default_parameters_from_config(task_id)
            if default_params:
                # Start with defaults, then update with user parameters
                merged_params = default_params.copy()
                merged_params.update(task_info.parameters)
                task_info.parameters = merged_params
                logger.info(f"Merged config defaults with task parameters for {task_id}")

            interval = task_info.parameters.get("interval", 1)
            if type(interval) not in (float, int) or not 0 < interval <= threading.TIMEOUT_MAX:
                logger.error(f"Invalid interval for task {task_id}")
                return False

            if replay and task_info.task_type != "ephemeris":
                raise ValueError("Historical replay is only available for ephemeris tasks")
            if (task_info.task_type == "ephemeris" and not replay
                    and task_info.parameters.get("data_source") != "manual"
                    and self.preloaded_excel_records
                    and self.preloaded_excel_records[-1]["ts"] < _ephemeris_target()):
                raise ValueError("星历已过期。请提供当前星历，或仅在仿真时明确指定 replay=true 回放历史记录")

            # Reset stop event
            task_info.stop_event.clear()

            # Create and start thread based on task type
            if task_info.task_type == "ephemeris":
                target_func = self._run_ephemeris_task
            elif task_info.task_type == "quaternion":
                target_func = self._run_quaternion_task
            elif task_info.task_type == "tod_broadcast":
                target_func = self._run_tod_broadcast_task
            elif task_info.task_type == "navigation":
                target_func = self._run_navigation_task
            else:
                logger.error(f"Unknown task type: {task_info.task_type}")
                return False

            thread = threading.Thread(
                target=target_func,
                args=(task_id, replay) if task_info.task_type == "ephemeris" else (task_id,),
                daemon=True,
                name=f"Task-{task_id}"
            )

            task_info.thread = thread
            task_info.status = TaskStatus.RUNNING
            task_info.start_time = datetime.now()
            task_info.error_message = None

            thread.start()
            logger.info(f"Started task {task_id}")
            return True

    def stop_task(self, task_id: str) -> bool:
        """
        Stop a background task

        Args:
            task_id: Task identifier

        Returns:
            bool: True if task stopped successfully
        """
        with self.lock:
            if task_id not in self.tasks:
                logger.error(f"Task {task_id} not found")
                return False

            task_info = self.tasks[task_id]

            if task_info.status != TaskStatus.RUNNING:
                logger.warning(f"Task {task_id} is not running")
                return False

            # Signal thread to stop
            task_info.stop_event.set()
            task_info.status = TaskStatus.STOPPED

            thread = task_info.thread

        # A worker can take the controller lock on exit. Join only after releasing it.
        if thread and thread is not threading.current_thread():
            thread.join(timeout=2.0)
            if thread.is_alive():
                logger.error(f"Task {task_id} has not stopped yet")
                return False
        logger.info(f"Stopped task {task_id}")
        return True

    def remove_task(self, task_id: str) -> bool:
        """
        Remove a task (stop it first if running)

        Args:
            task_id: Task identifier

        Returns:
            bool: True if task removed successfully
        """
        logger.debug(f"remove_task: Starting for task_id: {task_id}")

        # First, get task info and stop it if needed (outside of main lock)
        thread_to_join = None

        with self.lock:
            if task_id not in self.tasks:
                logger.error(f"Task {task_id} not found")
                return False

            task_info = self.tasks[task_id]

            # Stop task if running - do this inline to avoid lock reentry
            if task_info.status == TaskStatus.RUNNING:
                logger.info(f"remove_task: Stopping running task {task_id}")
                task_info.stop_event.set()
                task_info.status = TaskStatus.STOPPED

            # Store thread reference for joining outside the lock
            thread_to_join = task_info.thread

        # Join thread outside of lock to avoid blocking other operations
        if thread_to_join and thread_to_join.is_alive():
            logger.debug(f"remove_task: Waiting for thread of task {task_id} to finish")
            thread_to_join.join(timeout=2.0)
            if thread_to_join.is_alive():
                logger.warning(f"remove_task: Thread for task {task_id} did not finish within timeout")

        # Remove task from dictionary
        with self.lock:
            if task_id in self.tasks:  # Double check it's still there
                del self.tasks[task_id]
                logger.info(f"Removed task {task_id}")
                return True
            else:
                logger.warning(f"remove_task: Task {task_id} was already removed")
                return False

    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """
        Get task status information

        Args:
            task_id: Task identifier

        Returns:
            Dict with task status information or None if not found
        """
        logger.debug(f"get_task_status: Starting for task_id: {task_id}")
        logger.debug("get_task_status: About to acquire lock")

        with self.lock:
            logger.debug("get_task_status: Lock acquired successfully")
            if task_id not in self.tasks:
                logger.debug(f"get_task_status: Task {task_id} not found in tasks")
                return None

            task_info = self.tasks[task_id]
            logger.debug(f"get_task_status: Found task {task_id}, generating status dict")

            try:
                result = {
                    'task_id': task_info.task_id,
                    'task_type': task_info.task_type,
                    'status': task_info.status.value,
                    'start_time': task_info.start_time.isoformat() if task_info.start_time else None,
                    'error_message': task_info.error_message,
                    'parameters': task_info.parameters.copy(),
                    'is_alive': task_info.thread.is_alive() if task_info.thread else False
                }
                logger.debug(f"get_task_status: Successfully created result for {task_id}")
                return result
            except Exception as e:
                logger.error(f"get_task_status: Error creating result for {task_id}: {e}")
                return None

    def list_tasks(self) -> Dict[str, Dict[str, Any]]:
        """
        List all tasks and their status

        Returns:
            Dict of task information
        """
        current_time = time.time()
        # Only log INFO messages once per hour (3600 seconds)
        should_log_info = (current_time - self._last_list_tasks_log_time) >= 3600.0

        if should_log_info:
            logger.info("list_tasks: Starting")
            self._last_list_tasks_log_time = current_time
        else:
            logger.debug("list_tasks: Starting")

        logger.debug("list_tasks: About to acquire lock")

        with self.lock:
            logger.debug("list_tasks: Lock acquired successfully")
            result = {}
            task_ids = list(self.tasks.keys())

            if should_log_info:
                logger.info(f"list_tasks: Found {len(task_ids)} tasks: {task_ids}")
            else:
                logger.debug(f"list_tasks: Found {len(task_ids)} tasks: {task_ids}")

            for task_id in task_ids:
                logger.debug(f"list_tasks: Processing task {task_id}")
                try:
                    # Generate task status directly without calling get_task_status
                    # (which would try to acquire the lock again, causing deadlock)
                    task_info = self.tasks[task_id]
                    task_status = {
                        'task_id': task_info.task_id,
                        'task_type': task_info.task_type,
                        'status': task_info.status.value,
                        'start_time': task_info.start_time.isoformat() if task_info.start_time else None,
                        'error_message': task_info.error_message,
                        'parameters': task_info.parameters.copy(),
                        'is_alive': task_info.thread.is_alive() if task_info.thread else False
                    }
                    result[task_id] = task_status
                    logger.debug(f"list_tasks: Successfully processed task {task_id}")
                except Exception as e:
                    logger.error(f"list_tasks: Error processing task {task_id}: {e}")

            if should_log_info:
                logger.info(f"list_tasks: Completed successfully, returning {len(result)} tasks")
            else:
                logger.debug(f"list_tasks: Completed successfully, returning {len(result)} tasks")
            return result

    def stop_all_tasks(self) -> int:
        """
        Stop all running tasks

        Returns:
            Number of tasks stopped
        """
        with self.lock:
            running = [task_id for task_id, task in self.tasks.items() if task.status == TaskStatus.RUNNING]
        return sum(self.stop_task(task_id) for task_id in running)

    def refresh_defaults(self, defaults):
        """Refresh future runs without replacing an explicitly scheduled task."""
        with self.lock:
            for task_id, config in defaults.items():
                task = self.tasks.get(task_id)
                if task and task_id not in self.scheduled_tasks:
                    task.parameters = config.get("parameters", {}).copy()

    def _run_ephemeris_task(self, task_id: str, replay: bool = False):
        """Run ephemeris task in background thread"""
        logger.info(f"=== Starting ephemeris task {task_id} ===")
        try:
            task_info = self.tasks[task_id]
            params = task_info.parameters.copy()
            logger.info(f"Task {task_id} parameters: {params}")

            # Set continuous_send to False since we control the loop
            params['continuous_send'] = False
            interval = params.pop('interval', 1)
            logger.info(f"Task {task_id} interval set to: {interval}s")

            # Convert hex string parameters to bytes if needed
            if 'cell_id' in params and isinstance(params['cell_id'], str):
                logger.debug(f"Task {task_id} converting cell_id from hex string: {params['cell_id']}")
                params['cell_id'] = bytes.fromhex(params['cell_id'])
            if 'semi_major_5bytes' in params and isinstance(params['semi_major_5bytes'], str):
                logger.debug(f"Task {task_id} converting semi_major_5bytes from hex string: {params['semi_major_5bytes']}")
                params['semi_major_5bytes'] = bytes.fromhex(params['semi_major_5bytes'])

            if params.pop("data_source", None) == "manual" and not replay:
                self._repeat_ephemeris(task_info, params, interval)
                return
            while not self._ephemeris_data_ready.is_set():
                if task_info.stop_event.wait(timeout=0.1):
                    return
            excel_records = self.preloaded_excel_records
            semi_major_map_by_sec = self.preloaded_semi_major_map_by_sec

            if excel_records is None or (isinstance(excel_records, list) and len(excel_records) == 0):
                logger.info(f"Task {task_id} checking for Excel-based simulation data...")
                try:

                    excel_dir = data_path('ftp_data', 'ephemeris_sim_data')
                    logger.info(f"Task {task_id} Excel directory path: {excel_dir}")
                    if os.path.isdir(excel_dir):
                        logger.info(f"Task {task_id} Excel directory exists, searching for .xlsx files...")
                        xlsx_files = sorted(
                            glob.glob(os.path.join(excel_dir, '*.xlsx')),
                            key=lambda p: os.path.getmtime(p),
                            reverse=True
                        )
                        logger.info(f"Task {task_id} found {len(xlsx_files)} Excel files: {xlsx_files}")
                    else:
                        logger.info(f"Task {task_id} Excel directory does not exist: {excel_dir}")
                        xlsx_files = []
                    if xlsx_files:
                        latest_file = xlsx_files[0]
                        logger.info(f"Task {task_id} Ephemeris Excel detected: {latest_file}")
                        try:
                            import pandas as pd  # type: ignore
                            logger.info(f"Task {task_id} pandas available for Excel parsing")
                        except Exception as e:
                            logger.warning(f"Task {task_id} pandas not available: {e}")
                            pd = None  # type: ignore
                        if pd is not None:
                            try:
                                logger.info(f"Task {task_id} parsing Excel file: {latest_file}")
                                xls = pd.ExcelFile(latest_file)
                                logger.info(f"Task {task_id} Excel sheets available: {xls.sheet_names}")
                                def _find_sheet(candidates):
                                    lower_to_name = {name.lower(): name for name in xls.sheet_names}
                                    for cand in candidates:
                                        for k, v in lower_to_name.items():
                                            if cand in k:
                                                return v
                                    return None
                                ecef_sheet = _find_sheet(['ecef_rv', 'ecef_r', 'ecef'])
                                if ecef_sheet:
                                    logger.info(f"Task {task_id} Reading ECEF sheet: {ecef_sheet}")
                                    df = pd.read_excel(xls, sheet_name=ecef_sheet)
                                    logger.info(f"Task {task_id} Excel raw DataFrame shape: {df.shape}")
                                    logger.info(f"Task {task_id} Excel columns: {df.columns.tolist()}")
                                    def _find_col(df_in, candidates):
                                        cols = list(df_in.columns)
                                        lower_map = {str(c).strip().lower(): c for c in cols}
                                        for cand in candidates:
                                            if cand in lower_map:
                                                return lower_map[cand]
                                        for cand in candidates:
                                            for lc, orig in lower_map.items():
                                                if cand in lc:
                                                    return orig
                                        return None
                                    time_col = _find_col(df, ['time (yyyy:mm:dd)', 'time'])
                                    x_col = _find_col(df, ['x (km)', 'x'])
                                    y_col = _find_col(df, ['y (km)', 'y'])
                                    z_col = _find_col(df, ['z (km)', 'z'])
                                    vx_col = _find_col(df, ['derivative x', 'vx', 'xdot', 'x dot'])
                                    vy_col = _find_col(df, ['derivative y', 'vy', 'ydot', 'y dot'])
                                    vz_col = _find_col(df, ['derivative z', 'vz', 'zdot', 'z dot'])
                                    if time_col and x_col and y_col and z_col and vx_col and vy_col and vz_col:
                                        logger.info(f"Task {task_id} ECEF sheet has {len(df)} total rows before parsing")
                                        logger.info(f"Task {task_id} Raw time column first 5 values: {df[time_col].head(5).tolist()}")
                                        logger.info(f"Task {task_id} Raw time column last 5 values: {df[time_col].tail(5).tolist()}")
                                        logger.info(f"Task {task_id} Raw time column data type: {df[time_col].dtype}")
                                        def _parse_time(s):
                                            try:
                                                return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S.%f')
                                            except Exception:
                                                try:
                                                    return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S')
                                                except Exception:
                                                    return None
                                        times = df[time_col].apply(_parse_time)
                                        logger.info(f"Task {task_id} Parsed times first 5 values: {times.head(5).tolist()}")
                                        logger.info(f"Task {task_id} Parsed times last 5 values: {times.tail(5).tolist()}")
                                        df = df.assign(_ts=times)
                                        null_count = df['_ts'].isna().sum()
                                        logger.info(f"Task {task_id} time parsing: {null_count} rows have invalid time (will be dropped)")
                                        if null_count > 0:
                                            logger.warning(f"Task {task_id} first few rows with invalid time: {df[df['_ts'].isna()].head()[[time_col]].to_dict('records')}")
                                        df = df.dropna(subset=['_ts'])
                                        logger.info(f"Task {task_id} after dropna: {len(df)} rows remaining")
                                        if not df.empty:
                                            logger.info(f"Task {task_id} ECEF time range: {df['_ts'].min()} to {df['_ts'].max()}")
                                            df['_ts_floor'] = df['_ts'].dt.floor('s')
                                            logger.info(f"Task {task_id} After floor, first 5 _ts_floor values: {df['_ts_floor'].head(5).tolist()}")
                                            logger.info(f"Task {task_id} After floor, last 5 _ts_floor values: {df['_ts_floor'].tail(5).tolist()}")
                                            logger.info(f"Task {task_id} Unique seconds before groupby: {df['_ts_floor'].nunique()}")
                                            df_sec = df.sort_values('_ts').groupby('_ts_floor', as_index=False).first()
                                            logger.info(f"Task {task_id} after downsampling to 1s: {len(df_sec)} records")
                                            logger.info(f"Task {task_id} downsampled time range: {df_sec['_ts_floor'].min()} to {df_sec['_ts_floor'].max()}")
                                            logger.info(f"Task {task_id} After groupby, first 5 _ts_floor values: {df_sec['_ts_floor'].head(5).tolist()}")
                                            logger.info(f"Task {task_id} After groupby, last 5 _ts_floor values: {df_sec['_ts_floor'].tail(5).tolist()}")
                                            def _to_int_pos_km(v):
                                                try:
                                                    return int(round((float(v) * 1000.0) / 1.3))
                                                except Exception:
                                                    return None
                                            def _to_int_vel_kmps(v):
                                                try:
                                                    return int(round((float(v) * 1000.0) / 0.06))
                                                except Exception:
                                                    return None
                                            recs = []
                                            skipped_rows = 0
                                            row_count = 0
                                            for idx, r in df_sec.iterrows():
                                                row_count += 1
                                                px = _to_int_pos_km(r[x_col])
                                                py = _to_int_pos_km(r[y_col])
                                                pz = _to_int_pos_km(r[z_col])
                                                vx = _to_int_vel_kmps(r[vx_col])
                                                vy = _to_int_vel_kmps(r[vy_col])
                                                vz = _to_int_vel_kmps(r[vz_col])
                                                if row_count == 1:
                                                    logger.info(f"Task {task_id} FIRST ROW conversion - Time: {r['_ts_floor']}, Raw X: {r[x_col]}, Y: {r[y_col]}, Z: {r[z_col]}")
                                                    logger.info(f"Task {task_id} FIRST ROW converted - px={px}, py={py}, pz={pz}, vx={vx}, vy={vy}, vz={vz}")
                                                if None not in (px, py, pz, vx, vy, vz):
                                                    recs.append({
                                                        'ts': r['_ts_floor'],
                                                        'position_x': px,
                                                        'position_y': py,
                                                        'position_z': pz,
                                                        'speed_x': vx,
                                                        'speed_y': vy,
                                                        'speed_z': vz,
                                                    })
                                                else:
                                                    skipped_rows += 1
                                                    if skipped_rows <= 3:
                                                        logger.warning(f"Task {task_id} skipped row at time {r.get('_ts_floor')}: px={px}, py={py}, pz={pz}, vx={vx}, vy={vy}, vz={vz}")
                                            if skipped_rows > 0:
                                                logger.warning(f"Task {task_id} total skipped {skipped_rows} rows due to conversion errors")
                                            if recs:
                                                excel_records = recs
                                                logger.info(f"Task {task_id} generated {len(excel_records)} ECEF records")
                                                logger.info(f"Task {task_id} first ECEF record time: {recs[0]['ts']}, pos=({recs[0]['position_x']}, {recs[0]['position_y']}, {recs[0]['position_z']})")
                                                logger.info(f"Task {task_id} last ECEF record time: {recs[-1]['ts']}, pos=({recs[-1]['position_x']}, {recs[-1]['position_y']}, {recs[-1]['position_z']})")
                                            else:
                                                logger.warning(f"Task {task_id} no valid ECEF records generated (all conversions failed?)")
                                eci_sheet = _find_sheet(['eci_六根数', 'eci', '六根'])
                                if eci_sheet:
                                    logger.info(f"Task {task_id} found ECI sheet: {eci_sheet}")
                                    df2 = pd.read_excel(xls, sheet_name=eci_sheet)
                                    logger.info(f"Task {task_id} ECI sheet has {len(df2)} total rows")
                                    def _find_col2(df_in, candidates):
                                        cols = list(df_in.columns)
                                        lower_map = {str(c).strip().lower(): c for c in cols}
                                        for cand in candidates:
                                            if cand in lower_map:
                                                return lower_map[cand]
                                        for cand in candidates:
                                            for lc, orig in lower_map.items():
                                                if cand in lc:
                                                    return orig
                                        return None
                                    time_col2 = _find_col2(df2, ['time (yyyy:mm:dd)', 'time'])
                                    sma_col = _find_col2(df2, ['semi-major axis (km)', 'semi-major axis', 'semi major'])
                                    ecc_col = _find_col2(df2, ['eccentricity', 'ecc'])
                                    inc_col = _find_col2(df2, ['inclination (rad)', 'inclination', 'incl'])
                                    raan_col = _find_col2(df2, ['raan (rad)', 'raan'])
                                    perigee_col = _find_col2(df2, ['arg of perigee (rad)', 'arg of perigee', 'argument of perigee', 'periapsis', 'perigee'])
                                    anom_col = _find_col2(df2, ['true anomaly (rad)', 'true anomaly', 'mean anomaly (rad)', 'mean anomaly', 'anomaly'])
                                    if time_col2 and sma_col:
                                        logger.info(f"Task {task_id} ECI sheet found time column: {time_col2}, semi-major axis column: {sma_col}")
                                        logger.info(
                                            f"Task {task_id} ECI orbital element columns - "
                                            f"ecc: {ecc_col}, inc: {inc_col}, raan: {raan_col}, "
                                            f"perigee: {perigee_col}, anomaly: {anom_col}"
                                        )
                                        def _parse_time2(s):
                                            try:
                                                return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S.%f')
                                            except Exception:
                                                try:
                                                    return datetime.strptime(str(s).strip(), '%Y:%m:%d:%H:%M:%S')
                                                except Exception:
                                                    return None
                                        df2 = df2.assign(_ts=df2[time_col2].apply(_parse_time2))
                                        null_count2 = df2['_ts'].isna().sum()
                                        logger.info(f"Task {task_id} ECI time parsing: {null_count2} rows have invalid time")
                                        df2 = df2.dropna(subset=['_ts'])
                                        logger.info(f"Task {task_id} ECI after dropna: {len(df2)} rows remaining")
                                        if not df2.empty:
                                            logger.info(f"Task {task_id} ECI time range: {df2['_ts'].min()} to {df2['_ts'].max()}")
                                            df2['_ts_floor'] = df2['_ts'].dt.floor('s')
                                            df2_sec = df2.sort_values('_ts').groupby('_ts_floor', as_index=False).first()
                                            logger.info(f"Task {task_id} ECI after downsampling to 1s: {len(df2_sec)} records")
                                            logger.info(f"Task {task_id} ECI downsampled time range: {df2_sec['_ts_floor'].min()} to {df2_sec['_ts_floor'].max()}")
                                            sec_map = {}
                                            _task_eci_first = True
                                            for _, r2 in df2_sec.iterrows():
                                                try:
                                                    actual_meters = float(r2[sma_col]) * 1000.0
                                                    field_value = (actual_meters - 6_500_000.0) / 4.249e-3
                                                    n = int(round(field_value))
                                                    if n < 0:
                                                        n = 0
                                                    if n >= (1 << 40):
                                                        n = (1 << 40) - 1
                                                    orbital_record: dict = {
                                                        'semi_major_5bytes': n.to_bytes(5, 'big', signed=False)
                                                    }
                                                    ecc_val = 0.0
                                                    if ecc_col:
                                                        ecc_val = float(r2[ecc_col])
                                                        # 3GPP: actual = field * 1.431e-8 (unsigned)
                                                        orbital_record['eccentricity'] = max(0, int(round(ecc_val / 1.431e-8)))
                                                    if inc_col:
                                                        inc_rad = float(r2[inc_col])
                                                        # 3GPP signed encoding:
                                                        #   positive field: actual = field * 2.341e-8
                                                        #   negative field: actual = field * 2.341e-8 + pi
                                                        if inc_rad < math.pi / 2.0:
                                                            orbital_record['inclination'] = int(round(inc_rad / 2.341e-8))
                                                        else:
                                                            orbital_record['inclination'] = int(round((inc_rad - math.pi) / 2.341e-8))
                                                    if raan_col:
                                                        raan_rad = float(r2[raan_col])
                                                        # 3GPP: actual = field * 2.341e-8 (unsigned)
                                                        orbital_record['ascending_longitude'] = max(0, int(round(raan_rad / 2.341e-8)))
                                                    if perigee_col:
                                                        perigee_rad = float(r2[perigee_col])
                                                        # 3GPP: actual = field * 2.341e-8 (unsigned)
                                                        orbital_record['perigee_argument'] = max(0, int(round(perigee_rad / 2.341e-8)))
                                                    if anom_col:
                                                        # Excel has True Anomaly; convert to Mean Anomaly
                                                        # For circular orbits (e≈0): Mean Anomaly = True Anomaly
                                                        true_anom_rad = float(r2[anom_col])
                                                        if ecc_val < 1e-10:
                                                            mean_anom_rad = true_anom_rad
                                                        else:
                                                            E = 2.0 * math.atan2(
                                                                math.sqrt(1.0 - ecc_val) * math.sin(true_anom_rad / 2.0),
                                                                math.sqrt(1.0 + ecc_val) * math.cos(true_anom_rad / 2.0)
                                                            )
                                                            mean_anom_rad = E - ecc_val * math.sin(E)
                                                        # 3GPP: actual = field * 2.341e-8 (unsigned)
                                                        orbital_record['mean_anomaly'] = max(0, int(round(mean_anom_rad / 2.341e-8)))
                                                    if _task_eci_first:
                                                        logger.info(
                                                            f"Task {task_id} ECI first record @ {r2['_ts_floor']}: "
                                                            f"sma {float(r2[sma_col]):.3f}km -> 3GPP field {n} "
                                                            f"(hex: {n.to_bytes(5, 'big', signed=False).hex().upper()})"
                                                        )
                                                        if 'eccentricity' in orbital_record:
                                                            logger.info(f"Task {task_id}   eccentricity: {ecc_val:.8f} -> field {orbital_record['eccentricity']} (÷1.431e-8)")
                                                        if 'inclination' in orbital_record:
                                                            _enc = "÷2.341e-8" if inc_rad >= 0 else "(−π)÷2.341e-8"
                                                            logger.info(f"Task {task_id}   inclination: {inc_rad:.6f} rad -> field {orbital_record['inclination']} ({_enc})")
                                                        if 'ascending_longitude' in orbital_record:
                                                            logger.info(f"Task {task_id}   ascending_longitude (RAAN): {raan_rad:.6f} rad -> field {orbital_record['ascending_longitude']} (÷2.341e-8)")
                                                        if 'perigee_argument' in orbital_record:
                                                            logger.info(f"Task {task_id}   perigee_argument: {perigee_rad:.6f} rad -> field {orbital_record['perigee_argument']} (÷2.341e-8)")
                                                        if 'mean_anomaly' in orbital_record:
                                                            logger.info(
                                                                f"Task {task_id}   mean_anomaly (true_anom={true_anom_rad:.6f} rad"
                                                                + (f", e={ecc_val:.8f}, via Kepler E={E:.6f} rad" if ecc_val >= 1e-10 else ", e≈0 direct")
                                                                + f"): {mean_anom_rad:.6f} rad -> field {orbital_record['mean_anomaly']} (÷2.341e-8)"
                                                            )
                                                        _task_eci_first = False
                                                    else:
                                                        logger.debug(
                                                            f"Task {task_id} ECI record @ {r2['_ts_floor']}: "
                                                            + ", ".join(f"{k}={v.hex().upper() if isinstance(v, bytes) else v}" for k, v in orbital_record.items())
                                                        )
                                                    sec_map[r2['_ts_floor']] = orbital_record
                                                except Exception:
                                                    continue
                                            if sec_map:
                                                semi_major_map_by_sec = sec_map
                                                logger.info(
                                                    f"Task {task_id} generated orbital elements map: {len(sec_map)} entries, "
                                                    f"fields per record: {list(next(iter(sec_map.values())).keys())}"
                                                )
                            except Exception as e:
                                logger.warning(f"Failed parsing Excel ephemeris data: {e}")
                except Exception as e:
                    logger.warning(f"Excel ephemeris detection error: {e}")

            txt_records = self.preloaded_txt_records
            if not excel_records and not txt_records:
                logger.info(f"Task {task_id} no Excel data available, checking for TXT-based simulation data...")
                try:


                    # Only check ftp_data location for txt files
                    txt_dirs = [
                        data_path('ftp_data', 'ephemeris_sim_data')
                    ]

                    for txt_dir in txt_dirs:
                        logger.info(f"Task {task_id} checking TXT directory: {txt_dir}")
                        if os.path.isdir(txt_dir):
                            logger.info(f"Task {task_id} TXT directory exists, searching for files...")
                            # Look for Classical Orbit Elements and Position Velocity files
                            orbit_files = sorted(
                                glob.glob(os.path.join(txt_dir, '*Classical Orbit Elements*.txt')),
                                key=lambda p: os.path.getmtime(p),
                                reverse=True
                            )
                            position_files = sorted(
                                glob.glob(os.path.join(txt_dir, '*Position Velocity*.txt')),
                                key=lambda p: os.path.getmtime(p),
                                reverse=True
                            )

                            logger.info(f"Task {task_id} found {len(orbit_files)} orbit files: {orbit_files}")
                            logger.info(f"Task {task_id} found {len(position_files)} position files: {position_files}")

                            if orbit_files and position_files:
                                orbit_file = orbit_files[0]
                                position_file = position_files[0]
                                logger.info(f"Task {task_id} TXT Ephemeris files detected: {orbit_file}, {position_file}")

                                # Parse TXT files
                                logger.info(f"Task {task_id} parsing TXT ephemeris files...")
                                txt_records = self._parse_txt_ephemeris_files(orbit_file, position_file)
                                if txt_records:
                                    logger.info(f"Task {task_id} successfully parsed {len(txt_records)} TXT ephemeris records")
                                    break  # Found and parsed successfully, exit loop
                                else:
                                    logger.warning(f"Task {task_id} failed to parse TXT ephemeris files")
                            else:
                                logger.info(f"Task {task_id} no matching TXT files found in {txt_dir}")
                        else:
                            logger.info(f"Task {task_id} TXT directory does not exist: {txt_dir}")

                except Exception as e:
                    logger.warning(f"TXT ephemeris detection error: {e}")

            # If we have Excel records, use system-time-aligned sending:
            # each iteration computes target = floor(now) + 3s and sends the
            # matching ephemeris record, keeping the transmission 3 seconds
            # ahead of the current system time.
            if excel_records:
                logger.info(f"Starting ephemeris task {task_id} using Excel data with 1s interval, total {len(excel_records)} samples")
                logger.info(f"Task {task_id} ephemeris time range: {excel_records[0]['ts']} to {excel_records[-1]['ts']}")
                interval = 1
                beidou_epoch = datetime(2006, 1, 1, 0, 0, 0)
                sent_count = 0
                skipped_count = 0

                # Build O(1) lookup table keyed by second-floored timestamp
                records_by_ts = {rec['ts']: rec for rec in excel_records}
                last_ts = excel_records[-1]['ts']

                replay_records = iter(excel_records) if replay else None
                logger.info(f"Task {task_id} replay={replay}, last valid target: {last_ts}")

                while not task_info.stop_event.is_set():
                    if replay_records is not None:
                        rec = next(replay_records, None)
                        if rec is None:
                            break
                        target_ts = rec["ts"]
                    else:
                        target_ts = _ephemeris_target()
                        if target_ts > last_ts:
                            if not sent_count:
                                raise ValueError("星历已过期。请提供当前星历，或仅在仿真时指定 replay=true")
                            break
                        rec = records_by_ts.get(target_ts)
                    if rec is None:
                        skipped_count += 1
                        logger.debug(f"Ephemeris task {task_id} no record for target {target_ts} (now+3s), skipping")
                    else:
                        try:
                            send_params = params.copy()
                            send_params.update(
                                position_x=rec['position_x'],
                                position_y=rec['position_y'],
                                position_z=rec['position_z'],
                                speed_x=rec['speed_x'],
                                speed_y=rec['speed_y'],
                                speed_z=rec['speed_z'],
                            )
                            if rec['ts'] is not None:
                                time_seconds = int((rec['ts'] - beidou_epoch).total_seconds())
                                time_decimal = int(rec['ts'].microsecond / 16)
                                send_params['time_seconds'] = time_seconds
                                send_params['time_decimal'] = time_decimal
                                logger.debug(f"Ephemeris task {task_id} target {target_ts} -> record {rec['ts']} -> BeiDou {time_seconds}s + {time_decimal}*16us")

                            if semi_major_map_by_sec and rec.get('ts') in semi_major_map_by_sec:
                                send_params.update(semi_major_map_by_sec[rec['ts']])

                            send_params.pop('data_source', None)

                            ephemeris.send_satellite_ephemeris(**send_params)
                            sent_count += 1

                            if sent_count == 1:
                                logger.info(f"Task {task_id} FIRST SEND - target={target_ts} UTC, "
                                            f"Pos: ({rec['position_x']}, {rec['position_y']}, {rec['position_z']}), "
                                            f"Vel: ({rec['speed_x']}, {rec['speed_y']}, {rec['speed_z']})")
                            elif sent_count % 10 == 0:
                                logger.debug(f"Ephemeris task {task_id} sent {sent_count} records, last target: {target_ts}")
                            else:
                                logger.debug(f"Ephemeris task {task_id} sent record @ {rec['ts']} (target={target_ts})")
                        except Exception as e:
                            logger.error(f"Error in ephemeris task {task_id} (Excel): {e}")
                            task_info.error_message = str(e)
                            task_info.status = TaskStatus.ERROR
                            break

                    if task_info.stop_event.wait(timeout=interval):
                        break

                logger.info(f"Task {task_id} Excel ephemeris completed: sent {sent_count}, skipped {skipped_count} (no matching record)")

                if task_info.status == TaskStatus.RUNNING and not task_info.stop_event.is_set():
                    task_info.status = TaskStatus.STOPPED
                return

            # If we have TXT records, override interval to 1s and stream them
            if txt_records:
                logger.info(f"Starting ephemeris task {task_id} using TXT data with 1s interval, total {len(txt_records)} samples")
                interval = 1
                for rec in txt_records:
                    if task_info.stop_event.is_set():
                        break
                    try:
                        send_params = params.copy()
                        send_params.update(
                            position_x=rec['position_x'],
                            position_y=rec['position_y'],
                            position_z=rec['position_z'],
                            speed_x=rec['speed_x'],
                            speed_y=rec['speed_y'],
                            speed_z=rec['speed_z'],
                        )
                        # Add time parameters if timestamp is available (already in BeiDou time from _parse_txt_ephemeris_files)
                        if 'time_seconds' in rec and rec['time_seconds'] is not None:
                            send_params['time_seconds'] = rec['time_seconds']
                            send_params['time_decimal'] = rec.get('time_decimal', 0x1234)
                            logger.debug(f"Ephemeris task {task_id} using BeiDou time {rec['time_seconds']}s + {rec.get('time_decimal', 0x1234)}*16us from TXT data")

                        # Add orbital parameters if available
                        if 'semi_major_5bytes' in rec:
                            send_params['semi_major_5bytes'] = rec['semi_major_5bytes']
                        if 'eccentricity' in rec:
                            send_params['eccentricity'] = rec['eccentricity']
                        if 'perigee_argument' in rec:
                            send_params['perigee_argument'] = rec['perigee_argument']
                        if 'ascending_longitude' in rec:
                            send_params['ascending_longitude'] = rec['ascending_longitude']
                        if 'inclination' in rec:
                            send_params['inclination'] = rec['inclination']
                        if 'mean_anomaly' in rec:
                            send_params['mean_anomaly'] = rec['mean_anomaly']

                        # Remove data_source parameter as it's not supported by send_satellite_ephemeris
                        send_params.pop('data_source', None)

                        ephemeris.send_satellite_ephemeris(**send_params)
                        logger.debug(f"Ephemeris task {task_id} sent TXT-based data @ {rec.get('utc_time')}")
                    except Exception as e:
                        logger.error(f"Error in ephemeris task {task_id} (TXT): {e}")
                        task_info.error_message = str(e)
                        task_info.status = TaskStatus.ERROR
                        break
                    if task_info.stop_event.wait(timeout=interval):
                        break

                # If we finished naturally without error and not stopped, mark stopped
                if task_info.status == TaskStatus.RUNNING and not task_info.stop_event.is_set():
                    task_info.status = TaskStatus.STOPPED
                return

            if replay:
                raise ValueError("No ephemeris records available for historical replay")
            self._repeat_ephemeris(task_info, params, interval)

        except Exception as e:
            logger.error(f"Critical error in ephemeris task {task_id}: {e}")
            with self.lock:
                self.tasks[task_id].error_message = str(e)
                self.tasks[task_id].status = TaskStatus.ERROR

    def _repeat_ephemeris(self, task_info, params, interval):
        while not task_info.stop_event.is_set():
            ephemeris.send_satellite_ephemeris(**params)
            if task_info.stop_event.wait(timeout=interval):
                break

    def _parse_txt_ephemeris_files(self, orbit_file: str, position_file: str) -> Optional[list]:
        """
        Parse TXT ephemeris files and convert to ephemeris parameters

        Args:
            orbit_file: Path to Classical Orbit Elements file
            position_file: Path to Position Velocity file

        Returns:
            List of ephemeris records or None if parsing failed
        """
        logger.info(f"Starting to parse TXT ephemeris files:")
        logger.info(f"  Orbit file: {orbit_file}")
        logger.info(f"  Position file: {position_file}")

        try:
            import math
            from datetime import datetime

            # Check if files exist
            if not os.path.exists(orbit_file):
                logger.error(f"Orbit file does not exist: {orbit_file}")
                return None
            if not os.path.exists(position_file):
                logger.error(f"Position file does not exist: {position_file}")
                return None

            logger.info(f"Both TXT files exist, starting to parse...")

            # Parse orbit elements file
            orbit_data = {}
            logger.info(f"Parsing orbit elements file: {orbit_file}")
            with open(orbit_file, 'r', encoding='utf-8') as f:
                lines = f.readlines()
                logger.info(f"Read {len(lines)} lines from orbit file")

                parsed_orbit_lines = 0
                for line_num, line in enumerate(lines, 1):
                    line = line.strip()
                    if not line or line.startswith('Time') or line.startswith('-'):
                        logger.debug(f"Skipping header/empty line {line_num}: {line[:50]}...")
                        continue

                    parts = line.split()
                    if len(parts) >= 8:
                        try:
                            # Parse time: "25 Aug 2023 19:30:20.000"
                            time_str = ' '.join(parts[:4])  # "25 Aug 2023 19:30:20.000"
                            utc_time = datetime.strptime(time_str, '%d %b %Y %H:%M:%S.%f')

                            # Parse orbital elements
                            semi_major_km = float(parts[4])
                            eccentricity = float(parts[5])
                            inclination_deg = float(parts[6])
                            raan_deg = float(parts[7])
                            arg_perigee_deg = float(parts[8])
                            true_anomaly_deg = float(parts[9]) if len(parts) > 9 else 0.0
                            mean_anomaly_deg = float(parts[10]) if len(parts) > 10 else true_anomaly_deg

                            orbit_data[utc_time] = {
                                'semi_major_km': semi_major_km,
                                'eccentricity': eccentricity,
                                'inclination_deg': inclination_deg,
                                'raan_deg': raan_deg,
                                'arg_perigee_deg': arg_perigee_deg,
                                'mean_anomaly_deg': mean_anomaly_deg
                            }
                            parsed_orbit_lines += 1

                            if parsed_orbit_lines <= 3:  # Log first few records for debugging
                                logger.debug(f"Parsed orbit record {parsed_orbit_lines}: time={utc_time}, semi_major={semi_major_km}km, ecc={eccentricity}")

                        except Exception as e:
                            logger.warning(f"Failed to parse orbit line {line_num}: {line}, error: {e}")
                            continue
                    else:
                        logger.warning(f"Orbit line {line_num} has insufficient parts ({len(parts)} < 8): {line}")

                logger.info(f"Successfully parsed {parsed_orbit_lines} orbit records from {len(lines)} lines")

            # Parse position velocity file
            position_data = {}
            logger.info(f"Parsing position velocity file: {position_file}")
            with open(position_file, 'r', encoding='utf-8') as f:
                lines = f.readlines()
                logger.info(f"Read {len(lines)} lines from position file")

                parsed_position_lines = 0
                for line_num, line in enumerate(lines, 1):
                    line = line.strip()
                    if not line or line.startswith('Time') or line.startswith('-'):
                        logger.debug(f"Skipping header/empty line {line_num}: {line[:50]}...")
                        continue

                    parts = line.split()
                    if len(parts) >= 10:
                        try:
                            # Parse time: "25 Aug 2023 19:30:20.000"
                            time_str = ' '.join(parts[:4])  # "25 Aug 2023 19:30:20.000"
                            utc_time = datetime.strptime(time_str, '%d %b %Y %H:%M:%S.%f')

                            # Parse position and velocity
                            x_km = float(parts[4])
                            y_km = float(parts[5])
                            z_km = float(parts[6])
                            vx_km_s = float(parts[7])
                            vy_km_s = float(parts[8])
                            vz_km_s = float(parts[9])

                            position_data[utc_time] = {
                                'x_km': x_km,
                                'y_km': y_km,
                                'z_km': z_km,
                                'vx_km_s': vx_km_s,
                                'vy_km_s': vy_km_s,
                                'vz_km_s': vz_km_s
                            }
                            parsed_position_lines += 1

                            if parsed_position_lines <= 3:  # Log first few records for debugging
                                logger.debug(f"Parsed position record {parsed_position_lines}: time={utc_time}, pos=({x_km}, {y_km}, {z_km})km")

                        except Exception as e:
                            logger.warning(f"Failed to parse position line {line_num}: {line}, error: {e}")
                            continue
                    else:
                        logger.warning(f"Position line {line_num} has insufficient parts ({len(parts)} < 10): {line}")

                logger.info(f"Successfully parsed {parsed_position_lines} position records from {len(lines)} lines")

            # Merge data and convert units
            logger.info(f"Merging orbit and position data...")
            records = []
            common_times = set(orbit_data.keys()) & set(position_data.keys())
            logger.info(f"Found {len(common_times)} common time points between orbit and position data")
            logger.info(f"Orbit data has {len(orbit_data)} records, position data has {len(position_data)} records")

            if not common_times:
                logger.error("No common time points found between orbit and position files!")
                logger.info(f"Sample orbit times: {sorted(list(orbit_data.keys()))[:5]}")
                logger.info(f"Sample position times: {sorted(list(position_data.keys()))[:5]}")
                return None

            converted_records = 0
            for utc_time in sorted(common_times):
                try:
                    orbit = orbit_data[utc_time]
                    position = position_data[utc_time]

                    # Convert UTC to BeiDou time (seconds since 2006-01-01 00:00:00)
                    beidou_epoch = datetime(2006, 1, 1, 0, 0, 0)
                    time_seconds = int((utc_time - beidou_epoch).total_seconds())
                    # Calculate decimal seconds (16us per bit)
                    microseconds = utc_time.microsecond
                    time_decimal = int(microseconds / 16)  # Convert to 16us units

                    # Convert position from km to 3GPP integer field values (unit: 1.3m)
                    position_x = int(round((position['x_km'] * 1000.0) / 1.3))
                    position_y = int(round((position['y_km'] * 1000.0) / 1.3))
                    position_z = int(round((position['z_km'] * 1000.0) / 1.3))

                    # Convert velocity from km/s to 3GPP integer field values (unit: 0.06m/s)
                    speed_x = int(round((position['vx_km_s'] * 1000.0) / 0.06))
                    speed_y = int(round((position['vy_km_s'] * 1000.0) / 0.06))
                    speed_z = int(round((position['vz_km_s'] * 1000.0) / 0.06))

                    # Convert semi-major axis to 5-byte field value (3GPP scaling)
                    # 3GPP: actual_value(m) = 6_500_000 + field_value * 4.249e-3
                    # Encode field_value = (actual_value(m) - 6_500_000) / 4.249e-3
                    semi_major_m = orbit['semi_major_km'] * 1000.0
                    semi_major_field = (semi_major_m - 6_500_000.0) / 4.249e-3
                    semi_major_int = int(round(semi_major_field))
                    if semi_major_int < 0:
                        semi_major_int = 0
                    if semi_major_int >= (1 << 40):
                        semi_major_int = (1 << 40) - 1
                    semi_major_5bytes = semi_major_int.to_bytes(5, 'big', signed=False)

                    # Convert eccentricity to 3GPP integer field value
                    eccentricity_field = int(round(orbit['eccentricity'] / 1.431e-8))

                    # Convert angles from degrees to 3GPP integer field values (unit: 2.341e-8 rad)
                    # inclination signed encoding: positive field -> actual = field*2.341e-8;
                    #                              negative field -> actual = field*2.341e-8 + pi
                    _inc_rad = math.radians(orbit['inclination_deg'])
                    if _inc_rad < math.pi / 2.0:
                        inclination_field = int(round(_inc_rad / 2.341e-8))
                    else:
                        inclination_field = int(round((_inc_rad - math.pi) / 2.341e-8))
                    ascending_longitude_field = int(round(math.radians(orbit['raan_deg']) / 2.341e-8))
                    perigee_argument_field = int(round(math.radians(orbit['arg_perigee_deg']) / 2.341e-8))
                    mean_anomaly_field = int(round(math.radians(orbit['mean_anomaly_deg']) / 2.341e-8))

                    record = {
                        'utc_time': utc_time,
                        'time_seconds': time_seconds,
                        'time_decimal': time_decimal,
                        'position_x': position_x,
                        'position_y': position_y,
                        'position_z': position_z,
                        'speed_x': speed_x,
                        'speed_y': speed_y,
                        'speed_z': speed_z,
                        'semi_major_5bytes': semi_major_5bytes,
                        'eccentricity': eccentricity_field,
                        'inclination': inclination_field,
                        'ascending_longitude': ascending_longitude_field,
                        'perigee_argument': perigee_argument_field,
                        'mean_anomaly': mean_anomaly_field
                    }
                    records.append(record)
                    converted_records += 1

                    if converted_records <= 3:  # Log first few converted records for debugging
                        logger.debug(f"Converted record {converted_records}: time={utc_time}, pos_x={position_x}, speed_x={speed_x}")

                except Exception as e:
                    logger.warning(f"Failed to process record for time {utc_time}: {e}")
                    continue

            if records:
                logger.info(f"Successfully converted {len(records)} TXT ephemeris records")
                logger.info(f"Time range: {min(r['utc_time'] for r in records)} to {max(r['utc_time'] for r in records)}")
                return records
            else:
                logger.warning("No valid records found in TXT files after conversion")
                return None

        except Exception as e:
            logger.error(f"Error parsing TXT ephemeris files: {e}")
            import traceback
            logger.error(f"Traceback: {traceback.format_exc()}")
            return None

    def _run_quaternion_task(self, task_id: str):
        """Run quaternion task in background thread"""
        try:
            task_info = self.tasks[task_id]
            params = task_info.parameters.copy()

            # Set continuous_send to False since we control the loop
            params['continuous_send'] = False
            interval = params.pop('interval', 1)

            logger.info(f"Starting quaternion task {task_id} with interval {interval}s")

            while not task_info.stop_event.is_set():
                try:
                    quaternion.send_satellite_quaternion(**params)
                    logger.debug(f"Quaternion task {task_id} sent data")
                except Exception as e:
                    logger.error(f"Error in quaternion task {task_id}: {e}")
                    task_info.error_message = str(e)
                    task_info.status = TaskStatus.ERROR
                    break

                # Wait for interval or stop signal
                if task_info.stop_event.wait(timeout=interval):
                    break

        except Exception as e:
            logger.error(f"Critical error in quaternion task {task_id}: {e}")
            with self.lock:
                self.tasks[task_id].error_message = str(e)
                self.tasks[task_id].status = TaskStatus.ERROR

    def _run_tod_broadcast_task(self, task_id: str):
        """Run TOD broadcast task in background thread"""
        try:
            task_info = self.tasks[task_id]
            params = task_info.parameters.copy()

            # Set continuous_send to False since we control the loop
            params['continuous_send'] = False
            interval = params.pop('interval', 1)

            # Get starting time from user input or use current time
            start_integer_seconds = params.get('integer_seconds')
            if start_integer_seconds is None:
                # Prefer config-defined fixed start time; fall back to current system time
                start_integer_seconds = self._load_tod_fixed_start_seconds()
                if start_integer_seconds is None:
                    start_integer_seconds = int(time.time())

            current_us = start_integer_seconds * 1_000_000 + (params.get("decimal_seconds") or 0)
            step_us = round(interval * 1_000_000)

            logger.info(f"Starting TOD broadcast task {task_id} with interval {interval}s (starting from timestamp {start_integer_seconds}, auto-incrementing)")

            while not task_info.stop_event.is_set():
                try:
                    params["integer_seconds"], params["decimal_seconds"] = divmod(current_us, 1_000_000)
                    tod_broadcast.send_tod_broadcast(**params)
                    current_us += step_us

                except Exception as e:
                    logger.error(f"Error in TOD broadcast task {task_id}: {e}")
                    task_info.error_message = str(e)
                    task_info.status = TaskStatus.ERROR
                    break

                # Wait for interval or stop signal
                if task_info.stop_event.wait(timeout=interval):
                    break

        except Exception as e:
            logger.error(f"Critical error in TOD broadcast task {task_id}: {e}")
            with self.lock:
                self.tasks[task_id].error_message = str(e)
                self.tasks[task_id].status = TaskStatus.ERROR

    def _run_navigation_task(self, task_id: str):
        """Run navigation task in background thread"""
        try:
            task_info = self.tasks[task_id]
            params = task_info.parameters.copy()

            # Set continuous_send to False since we control the loop
            params['continuous_send'] = False
            interval = params.pop('interval', 1)

            logger.info(f"Starting navigation task {task_id} with interval {interval}s")

            while not task_info.stop_event.is_set():
                try:
                    navigation.send_gnss_navigation_parameters(**params)
                    logger.debug(f"Navigation task {task_id} sent data")
                except Exception as e:
                    logger.error(f"Error in navigation task {task_id}: {e}")
                    task_info.error_message = str(e)
                    task_info.status = TaskStatus.ERROR
                    break

                # Wait for interval or stop signal
                if task_info.stop_event.wait(timeout=interval):
                    break

        except Exception as e:
            logger.error(f"Critical error in navigation task {task_id}: {e}")
            with self.lock:
                self.tasks[task_id].error_message = str(e)
                self.tasks[task_id].status = TaskStatus.ERROR

    def _start_scheduler(self):
        """
        Start the task scheduler thread
        """
        if not self.scheduler_running:
            self.scheduler_stop_event.clear()
            self.scheduler_thread = threading.Thread(
                target=self._scheduler_loop,
                daemon=True,
                name="TaskScheduler"
            )
            self.scheduler_running = True
            self.scheduler_thread.start()
            logger.info("Task scheduler started")

    def _stop_scheduler(self):
        """
        Stop the task scheduler thread
        """
        if self.scheduler_running:
            self.scheduler_stop_event.set()
            self.scheduler_running = False
            if self.scheduler_thread and self.scheduler_thread.is_alive():
                self.scheduler_thread.join(timeout=2.0)
            logger.info("Task scheduler stopped")

    def _scheduler_loop(self):
        """
        Main scheduler loop that checks for scheduled tasks
        """
        logger.info("Task scheduler loop started")

        while not self.scheduler_stop_event.is_set():
            try:
                current_time = time.time()
                tasks_to_start = []

                # Check scheduled tasks
                with self.lock:
                    for task_id, schedule_info in list(self.scheduled_tasks.items()):
                        scheduled_time = schedule_info.get('scheduled_time')
                        if scheduled_time and current_time >= scheduled_time.timestamp():
                            tasks_to_start.append(task_id)
                            # Remove from scheduled tasks once triggered
                            del self.scheduled_tasks[task_id]
                            logger.info(f"Scheduled task {task_id} triggered at {current_time}")

                # Start triggered tasks (outside of lock to avoid deadlock)
                for task_id in tasks_to_start:
                    try:
                        if self.start_task(task_id):
                            logger.info(f"Successfully started scheduled task: {task_id}")
                        else:
                            logger.warning(f"Failed to start scheduled task: {task_id}")
                    except Exception as e:
                        logger.error(f"Error starting scheduled task {task_id}: {e}")

                # Sleep for 1 second before next check
                if not self.scheduler_stop_event.wait(timeout=1.0):
                    continue
                else:
                    break

            except Exception as e:
                logger.error(f"Error in scheduler loop: {e}")
                # Continue running even if there's an error
                time.sleep(1)

        logger.info("Task scheduler loop ended")

    def schedule_task(self, task_id: str, task_type: str, parameters: Dict[str, Any],
                     scheduled_time: datetime) -> bool:
        """
        Schedule a task to start at a specific time

        Args:
            task_id: Unique identifier for the task
            task_type: Type of task (ephemeris, quaternion, tod_broadcast, navigation)
            parameters: Task parameters
            scheduled_time: When to start the task

        Returns:
            bool: True if task scheduled successfully
        """
        try:
            # Check if task already exists
            with self.lock:
                task_exists = task_id in self.tasks

            if task_exists:
                # Task already exists, update its parameters and schedule it
                with self.lock:
                    task_info = self.tasks[task_id]
                    # Update task parameters with new ones
                    task_info.parameters.update(parameters)
                    task_info.task_type = task_type  # Update task type if different
                    logger.info(f"Updated existing task {task_id} parameters for scheduling")
            else:
                # Create the task first
                if not self.create_task(task_id, task_type, parameters):
                    logger.error(f"Failed to create task {task_id} for scheduling")
                    return False

            # Add to scheduled tasks
            with self.lock:
                self.scheduled_tasks[task_id] = {
                    'scheduled_time': scheduled_time,
                    'task_type': task_type,
                    'parameters': parameters.copy()
                }

            logger.info(f"Task {task_id} scheduled to start at {scheduled_time}")
            return True

        except Exception as e:
            logger.error(f"Error scheduling task {task_id}: {e}")
            return False

    def cancel_scheduled_task(self, task_id: str) -> bool:
        """
        Cancel a scheduled task

        Args:
            task_id: Task identifier

        Returns:
            bool: True if task was cancelled successfully
        """
        with self.lock:
            if task_id in self.scheduled_tasks:
                del self.scheduled_tasks[task_id]
                logger.info(f"Cancelled scheduled task: {task_id}")
                return True
            else:
                logger.warning(f"Scheduled task {task_id} not found")
                return False

    def list_scheduled_tasks(self) -> Dict[str, Dict[str, Any]]:
        """
        List all scheduled tasks

        Returns:
            Dict of scheduled task information
        """
        with self.lock:
            result = {}
            for task_id, schedule_info in self.scheduled_tasks.items():
                result[task_id] = {
                    'task_id': task_id,
                    'task_type': schedule_info['task_type'],
                    'scheduled_time': schedule_info['scheduled_time'].isoformat(),
                    'parameters': schedule_info['parameters'].copy()
                }
            return result

    def load_scheduled_tasks_from_config(self) -> int:
        """
        Load scheduled tasks from configuration file

        Returns:
            Number of tasks loaded
        """
        try:
            config_path = data_path('config', 'mcp_config.json')

            if not os.path.exists(config_path):
                logger.debug(f"Config file not found: {config_path}")
                return 0

            with open(config_path, 'r') as f:
                config = json.load(f)

            auto_start_tasks = config.get('auto_start_tasks', {})
            loaded_count = 0

            for task_id, task_config in auto_start_tasks.items():
                if not task_config.get('enabled', False):
                    continue

                scheduled_time_str = task_config.get('scheduled_start_time')
                if not scheduled_time_str:
                    continue

                try:
                    # Parse scheduled time (ISO format: YYYY-MM-DDTHH:MM:SS)
                    scheduled_time = datetime.fromisoformat(scheduled_time_str)

                    # Only schedule if the time is in the future
                    if scheduled_time.timestamp() > time.time():
                        task_type = task_config.get('type')
                        parameters = task_config.get('parameters', {})

                        if self.schedule_task(task_id, task_type, parameters, scheduled_time):
                            loaded_count += 1
                            logger.info(f"Loaded scheduled task {task_id} for {scheduled_time}")
                        else:
                            logger.warning(f"Failed to load scheduled task {task_id}")
                    else:
                        logger.info(f"Skipping past scheduled time for task {task_id}: {scheduled_time}")

                except ValueError as e:
                    logger.error(f"Invalid scheduled_start_time format for task {task_id}: {e}")
                except Exception as e:
                    logger.error(f"Error loading scheduled task {task_id}: {e}")

            logger.info(f"Loaded {loaded_count} scheduled tasks from config")
            return loaded_count

        except Exception as e:
            logger.error(f"Error loading scheduled tasks from config: {e}")
            return 0

    def __del__(self):
        """
        Cleanup when TaskController is destroyed
        """
        try:
            self._stop_scheduler()
        except Exception:
            pass

# Global task controller instance
task_controller = TaskController()
