#!/usr/bin/env python3
"""
Log Collector for Satellite Base Station System

This module provides functionality to collect logs from various components:
- OAM logs from main control board and baseband cards
- Protocol stack logs (STACK_CUCP, STACK_CUUP, STACK_DU)
- Support for both local and remote (SFTP) log collection
- Asynchronous log collection with task management

Test commands:
# List available components
python3 log_collector.py --list-components --current-time "2024-01-15 10:30:00" --issue-description "用户无法介入" --environment-info "灵犀10 电性件1+1" --service-name "Raven"

# Synchronous log collection commands:
# Collect all logs (synchronous)
python3 log_collector.py --all --current-time "2024-01-15 10:30:00" --issue-description "System issue analysis" --environment-info "Production environment" --service-name "System admin"

# Collect logs by hardware (single board)
python3 log_collector.py --hardware BPO1-D2000_1 --current-time "2024-01-15 10:30:00" --issue-description "CUUP board issue" --environment-info "Lab environment" --service-name "Test engineer"

# Collect logs by hardware (multiple boards)
python3 log_collector.py --hardware BPO1-D2000_1 BPO1-D2000_3 --current-time "2024-01-15 10:30:00" --issue-description "Multi-board connectivity issue" --environment-info "Test environment" --service-name "Network engineer"

# Collect logs by software (single component)
python3 log_collector.py --software STACK_CUCP --current-time "2024-01-15 10:30:00" --issue-description "用户无法接入" --environment-info "灵犀10 电性件1+1" --service-name "Raven"

# Collect logs by software (multiple components)
python3 log_collector.py --software STACK_CUCP STACK_CUUP DU_OAM --current-time "2024-01-15 10:30:00" --issue-description "Protocol stack coordination issue" --environment-info "Integration test environment" --service-name "System integrator"

# Asynchronous log collection commands:
# Collect all logs (asynchronous) - returns task ID immediately
python3 log_collector.py --all --async-mode --current-time "2024-01-15 10:30:00" --issue-description "Async system analysis" --environment-info "Production environment" --service-name "System admin"

# Collect logs by hardware (asynchronous, single board)
python3 log_collector.py --hardware BPO1-D2000_1 --async-mode --current-time "2024-01-15 10:30:00" --issue-description "Async CUUP board issue" --environment-info "Lab environment" --service-name "Test engineer"

# Collect logs by hardware (asynchronous, multiple boards)
python3 log_collector.py --hardware BPO1-D2000_1 BPO1-D2000_3 --async-mode --current-time "2024-01-15 10:30:00" --issue-description "Async multi-board issue" --environment-info "Test environment" --service-name "Network engineer"

# Collect logs by software (asynchronous, single component)
python3 log_collector.py --software STACK_CUCP --async-mode --current-time "2024-01-15 10:30:00" --issue-description "Async用户无法接入" --environment-info "灵犀10 电性件1+1" --service-name "Raven"

# Collect logs by software (asynchronous, multiple components)
python3 log_collector.py --software STACK_CUCP STACK_CUUP DU_OAM --async-mode --current-time "2024-01-15 10:30:00" --issue-description "Async protocol stack issue" --environment-info "Integration test environment" --service-name "System integrator"

# Custom output directory and SFTP credentials (synchronous)
python3 log_collector.py --all --current-time "2024-01-15 10:30:00" --issue-description "Custom collection" --environment-info "Custom environment" --service-name "Custom user" --output-dir "/custom/path/logs" --sftp-username "admin" --sftp-password "password"

# Custom output directory and SFTP credentials (asynchronous)
python3 log_collector.py --all --async-mode --current-time "2024-01-15 10:30:00" --issue-description "Async custom collection" --environment-info "Custom environment" --service-name "Custom user" --output-dir "/custom/path/logs" --sftp-username "admin" --sftp-password "password"

# Task management commands:
# Query specific task status
python3 log_collector.py --task-status <task_id>

# List all tasks
python3 log_collector.py --list-tasks

# Show help
python3 log_collector.py --help

"""

import os
import sys
import time
import logging
import tarfile
import tempfile
import shutil
import glob
import paramiko
import threading
import uuid
import concurrent.futures
from typing import List, Dict, Optional, Tuple, Union
from datetime import datetime
import json
from enum import Enum
import platform
import subprocess
import socket
if __package__:
    from . import board_access, runtime_settings, version_info

# Configure logging
logger = logging.getLogger(__name__)

class TaskStatus(Enum):
    """Task status enumeration"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

class TaskManager:
    """
    Task manager for handling asynchronous log collection tasks
    """

    def __init__(self, default_timeout_minutes: int = 30):
        self.tasks = {}
        self.lock = threading.Lock()
        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=3, thread_name_prefix="LogCollector")
        self.default_timeout_seconds = default_timeout_minutes * 60  # Convert minutes to seconds
        self.is_collecting = False  # Flag to track if a log collection task is currently running
        logger.info(f"TaskManager initialized with default timeout: {default_timeout_minutes} minutes")

    def create_task(self, task_type: str, parameters: Dict, timeout_seconds: int = None) -> str:
        """
        Create a new task

        Args:
            task_type: Type of task (e.g., 'collect_all', 'collect_by_hardware', 'collect_by_software')
            parameters: Task parameters
            timeout_seconds: Task timeout in seconds (defaults to default_timeout_seconds)

        Returns:
            Task ID

        Raises:
            RuntimeError: If a log collection task is already in progress
        """
        # Check if a log collection task is already running
        with self.lock:
            if self.is_collecting:
                raise RuntimeError("A log collection task is already in progress. Please wait for it to complete before starting a new collection.")

        task_id = str(uuid.uuid4())

        # Use provided timeout or default
        if timeout_seconds is None:
            timeout_seconds = self.default_timeout_seconds

        with self.lock:
            # Set the flag to indicate a collection is in progress
            self.is_collecting = True

            self.tasks[task_id] = {
                'id': task_id,
                'type': task_type,
                'status': TaskStatus.PENDING,
                'parameters': parameters,
                'created_at': datetime.now().isoformat(),
                'started_at': None,
                'completed_at': None,
                'progress': 0,
                'current_step': 'Initializing...',
                'result': None,
                'error': None,
                'total_steps': 0,
                'completed_steps': 0,
                'timeout_seconds': timeout_seconds,
                'timeout_at': None,  # Will be set when task starts
                'is_timeout': False
            }

        logger.info(f"Created task {task_id} of type {task_type} with timeout {timeout_seconds}s")
        return task_id

    def update_task_status(self, task_id: str, status: TaskStatus, **kwargs):
        """
        Update task status and other fields

        Args:
            task_id: Task ID
            status: New status
            **kwargs: Additional fields to update
        """
        with self.lock:
            if task_id in self.tasks:
                self.tasks[task_id]['status'] = status

                if status == TaskStatus.RUNNING and 'started_at' not in kwargs:
                    kwargs['started_at'] = datetime.now().isoformat()
                elif status in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED] and 'completed_at' not in kwargs:
                    kwargs['completed_at'] = datetime.now().isoformat()
                    # Clear the is_collecting flag when task completes/fails/is cancelled
                    self.is_collecting = False
                    logger.info(f"Log collection task {task_id} finished, is_collecting flag cleared")

                for key, value in kwargs.items():
                    self.tasks[task_id][key] = value

                logger.debug(f"Updated task {task_id} status to {status.value}")

    def update_task_progress(self, task_id: str, current_step: str, completed_steps: int = None, total_steps: int = None):
        """
        Update task progress

        Args:
            task_id: Task ID
            current_step: Description of current step
            completed_steps: Number of completed steps
            total_steps: Total number of steps
        """
        with self.lock:
            if task_id in self.tasks:
                self.tasks[task_id]['current_step'] = current_step

                if completed_steps is not None:
                    self.tasks[task_id]['completed_steps'] = completed_steps

                if total_steps is not None:
                    self.tasks[task_id]['total_steps'] = total_steps

                # Calculate progress percentage
                if self.tasks[task_id]['total_steps'] > 0:
                    progress = (self.tasks[task_id]['completed_steps'] / self.tasks[task_id]['total_steps']) * 100
                    self.tasks[task_id]['progress'] = min(100, max(0, progress))

                logger.debug(f"Updated task {task_id} progress: {current_step}")

    def get_task_status(self, task_id: str) -> Optional[Dict]:
        """
        Get task status

        Args:
            task_id: Task ID

        Returns:
            Task information or None if not found
        """
        with self.lock:
            if task_id in self.tasks:
                task_info = self.tasks[task_id].copy()
                # Convert enum to string for JSON serialization
                task_info['status'] = task_info['status'].value
                return task_info
            return None

    def submit_task(self, task_id: str, func, *args, **kwargs):
        """
        Submit task to executor with timeout control

        Args:
            task_id: Task ID
            func: Function to execute
            *args: Function arguments
            **kwargs: Function keyword arguments
        """
        def task_wrapper():
            try:
                # Update task status and set timeout timestamp
                timeout_seconds = self.tasks[task_id]['timeout_seconds']
                timeout_at = datetime.now().timestamp() + timeout_seconds

                self.update_task_status(task_id, TaskStatus.RUNNING, timeout_at=timeout_at)

                # Execute the function
                result = func(*args, **kwargs)

                # Check if task was cancelled due to timeout
                with self.lock:
                    if task_id in self.tasks and self.tasks[task_id]['is_timeout']:
                        logger.warning(f"Task {task_id} completed but was marked as timeout")
                        return result

                self.update_task_status(task_id, TaskStatus.COMPLETED, result=result)
                return result

            except concurrent.futures.TimeoutError:
                logger.error(f"Task {task_id} timed out after {timeout_seconds} seconds")
                self.update_task_status(task_id, TaskStatus.FAILED,
                                      error=f"Task timed out after {timeout_seconds} seconds",
                                      is_timeout=True)
                raise
            except Exception as e:
                logger.error(f"Task {task_id} failed: {str(e)}")
                self.update_task_status(task_id, TaskStatus.FAILED, error=str(e))
                raise

        # Submit task with timeout
        timeout_seconds = self.tasks[task_id]['timeout_seconds']
        future = self.executor.submit(task_wrapper)

        # Start a timeout monitoring thread
        def timeout_monitor():
            try:
                # Wait for the task to complete or timeout
                future.result(timeout=timeout_seconds)
            except concurrent.futures.TimeoutError:
                logger.warning(f"Task {task_id} exceeded timeout of {timeout_seconds} seconds")
                # Mark task as timed out and clear is_collecting flag
                with self.lock:
                    if task_id in self.tasks:
                        self.tasks[task_id]['is_timeout'] = True
                        self.tasks[task_id]['status'] = TaskStatus.FAILED
                        self.tasks[task_id]['error'] = f"Task timed out after {timeout_seconds} seconds"
                        self.tasks[task_id]['completed_at'] = datetime.now().isoformat()
                        # Clear the is_collecting flag on timeout
                        self.is_collecting = False
                        logger.info(f"Log collection task {task_id} timed out, is_collecting flag cleared")

                # Cancel the future if it's still running
                future.cancel()
            except Exception as e:
                # Task completed normally or with other error
                pass

        # Start timeout monitoring in a separate thread
        timeout_thread = threading.Thread(target=timeout_monitor, daemon=True)
        timeout_thread.start()

        return future

    def cleanup_old_tasks(self, max_age_hours: int = 24):
        """
        Clean up old completed/failed tasks

        Args:
            max_age_hours: Maximum age in hours for keeping tasks
        """
        cutoff_time = datetime.now().timestamp() - (max_age_hours * 3600)

        with self.lock:
            tasks_to_remove = []
            for task_id, task_info in self.tasks.items():
                if task_info['status'] in [TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED]:
                    created_time = datetime.fromisoformat(task_info['created_at']).timestamp()
                    if created_time < cutoff_time:
                        tasks_to_remove.append(task_id)

            for task_id in tasks_to_remove:
                del self.tasks[task_id]
                logger.info(f"Cleaned up old task {task_id}")

# Global task manager instance
task_manager = TaskManager()

class LogCollector:
    """
    Log collector for satellite base station system

    Supports collecting logs from:
    - Main control board (local access)
    - Baseband cards (SFTP access)
    - Different software components (OAM, STACK_CUCP, STACK_CUUP, STACK_DU)
    """

    # Hardware mapping: processFlag -> IP address
    HARDWARE_MAPPING = {
        'BPO1-D2000_1': '172.77.245.112',
        'BPO1-D2000_3': '172.77.245.113',
        'BPO3-D2000_1': '172.77.245.118'
    }

    # Logical mapping: processFlag -> IP address
    LOGICAL_MAPPING = {
        'CUUP_OAM': '172.77.245.112',
        'STACK_CUUP': '172.77.245.112',
        'DU_OAM': '172.77.245.113',
        'STACK_DU': '172.77.245.113',
        'DVB_OAM': '172.77.245.118'
    }

    # Software component definitions
    SOFTWARE_COMPONENTS = {
        'STACK_CUCP': {
            'location': 'local',
            'log_path': '/tmp/tmpfs/log/gnb_cucp/gnb_cucp-{timestamp}/',
            'type': 'stack'
        },
        'CUUP_OAM': {
            'location': 'remote',
            'ip': '172.77.245.112',
            'log_path': '/tmp/oam/log/',
            'type': 'oam_antenna'
        },
        'STACK_CUUP': {
            'location': 'remote',
            'ip': '172.77.245.112',
            'log_path': '/tmp/tmpfs/log/gnb_cuup/gnb_cuup-{timestamp}/',
            'type': 'stack'
        },
        'DU_OAM': {
            'location': 'remote',
            'ip': '172.77.245.113',
            'log_path': '/tmp/oam/log/',
            'type': 'oam_antenna'
        },
        'STACK_DU': {
            'location': 'remote',
            'ip': '172.77.245.113',
            'log_path': '/tmp/tmpfs/log/gnb_du/gnb_du-{timestamp}/',
            'type': 'stack'
        },
        'DVB_OAM': {
            'location': 'remote',
            'ip': '172.77.245.118',
            'log_path': ['/tmp/oam/log/', '/tmp/xw5gc/'],
            'type': 'oam_antenna'
        },
        'MAIN_OAM': {
            'location': 'local',
            'log_path': ['/tmp/oam/log/', '/opt/soft/Satellite_McpServer/logs'],
            'type': 'oam_antenna'
        }
    }

    # Hardware to software mapping
    HARDWARE_TO_SOFTWARE = {
        'BPO1-D2000_1': ['CUUP_OAM', 'STACK_CUUP'],
        'BPO1-D2000_3': ['DU_OAM', 'STACK_DU'],
        'BPO3-D2000_1': ['DVB_OAM']
    }

    # 默认项目代号。日志归属由项目（project_code）决定，不再按日志类型(oam/stack)硬编码。
    DEFAULT_PROJECT_CODE = 'oam_lx10'

    def __init__(self, sftp_username: str = None, sftp_password: str = None, task_id: str = None,
                 project_code: str = DEFAULT_PROJECT_CODE):
        """
        Initialize log collector

        Args:
            sftp_username: Username for SFTP connections
            sftp_password: Password for SFTP connections
            task_id: Optional task ID for progress tracking
            project_code: Project the collected logs belong to (日志平台据此归类，
                AIService 上传接口以 project_code 为准，不再按 oam/stack 日志类型推断)
        """
        self.sftp_username = sftp_username
        self.sftp_password = sftp_password
        self.task_id = task_id
        self.project_code = project_code or self.DEFAULT_PROJECT_CODE
        self.temp_dir = None
        self.collected_logs = []
        self.expected_name_components = None
        if __package__ and runtime_settings.desktop():
            host = os.environ.get("RAVEN_LX10_SSH_HOST") or os.environ.get("RAVEN_LX10_DEVICE_IP", "")
            cuup = os.environ.get("RAVEN_LX10_CUUP_IP") or self.HARDWARE_MAPPING["BPO1-D2000_1"]
            du = os.environ.get("RAVEN_LX10_DU_IP") or self.HARDWARE_MAPPING["BPO1-D2000_3"]
            dvb = os.environ.get("RAVEN_LX10_DVB_IP") or self.HARDWARE_MAPPING["BPO3-D2000_1"]
            targets = {
                "STACK_CUCP": host, "MAIN_OAM": host, "CUUP_OAM": cuup, "STACK_CUUP": cuup,
                "DU_OAM": du, "STACK_DU": du, "DVB_OAM": dvb,
            }
            self.SOFTWARE_COMPONENTS = {
                component: {**info, "location": "remote", "ip": targets[component]}
                for component, info in self.SOFTWARE_COMPONENTS.items()
            }
            self.SOFTWARE_COMPONENTS["MAIN_OAM"]["log_path"] = "/tmp/oam/log/"
            self.HARDWARE_MAPPING = dict(zip(self.HARDWARE_MAPPING, (cuup, du, dvb)))
            self.LOGICAL_MAPPING = {component: targets[component] for component in self.LOGICAL_MAPPING}

    def _create_temp_directory(self) -> str:
        """Create temporary directory for log collection"""
        if self.temp_dir is None:
            self.temp_dir = tempfile.mkdtemp(prefix='log_collection_')
            logger.info(f"Created temporary directory: {self.temp_dir}")
        return self.temp_dir

    def _cleanup_temp_directory(self):
        """Clean up temporary directory"""
        if self.temp_dir and os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir)
            logger.info(f"Cleaned up temporary directory: {self.temp_dir}")
            self.temp_dir = None

    def _predict_filename(self, components: List[str], current_time: str, output_dir: str) -> str:
        """
        Predict the final filename that will be generated for the log archive

        Args:
            components: List of component names that will be collected
            current_time: Current time string
            output_dir: Output directory path

        Returns:
            str: Predicted filename with full path
        """
        component_str = '_'.join(sorted([c.lower() for c in components])) if components else 'logs'
        timestamp = datetime.strptime(current_time, '%Y-%m-%d %H:%M:%S').strftime('%Y%m%d%H%M%S')
        filename = f"{component_str}_{timestamp}.tgz"
        return filename

    def _create_sftp_connection(self, ip_address: str) -> Tuple[paramiko.SSHClient, paramiko.SFTPClient]:
        """
        Create SFTP connection to remote host

        Args:
            ip_address: IP address of remote host

        Returns:
            Tuple of (SSH client, SFTP client)

        Raises:
            Exception: If connection fails
        """
        ssh_client = board_access.connect_ssh(
            ip_address, username=self.sftp_username, password=self.sftp_password, timeout=30
        )
        try:
            sftp_client = ssh_client.open_sftp()
            sftp_client.get_channel().settimeout(30)
            return ssh_client, sftp_client
        except BaseException:
            ssh_client.close()
            raise

    def _find_timestamped_directories(self, sftp_client: paramiko.SFTPClient, base_path: str) -> List[str]:
        """
        Find directories with timestamp pattern in remote path

        Args:
            sftp_client: SFTP client
            base_path: Base path to search (without timestamp part)

        Returns:
            List of found directory paths
        """
        try:
            # Extract the parent directory and pattern
            parent_dir = os.path.dirname(base_path.rstrip('/'))
            pattern_name = os.path.basename(base_path.rstrip('/'))

            # Remove the {timestamp} placeholder to get the prefix
            if '{timestamp}' in pattern_name:
                prefix = pattern_name.split('{timestamp}')[0]
            else:
                return [base_path]  # No timestamp pattern, return as-is

            logger.debug(f"Searching for directories matching pattern '{prefix}*' in {parent_dir}")

            # List directories in parent directory
            try:
                entries = sftp_client.listdir_attr(parent_dir)
            except FileNotFoundError:
                logger.warning(f"Directory not found: {parent_dir}")
                return []

            # Find matching directories
            matching_dirs = []
            for entry in entries:
                if entry.filename.startswith(prefix) and entry.st_mode and (entry.st_mode & 0o040000):  # Check if it's a directory
                    full_path = os.path.join(parent_dir, entry.filename)
                    matching_dirs.append(full_path)
                    logger.debug(f"Found matching directory: {full_path}")

            return sorted(matching_dirs)  # Sort to get most recent first

        except Exception as e:
            logger.error(f"Error finding timestamped directories in {base_path}: {str(e)}")
            return []

    def _collect_local_logs(self, log_path: Union[str, List[str]], component_name: str, current_time: str) -> bool:
        """
        Collect logs from local filesystem

        Args:
            log_path: Path to log directory (or list of paths)
            component_name: Name of the component
            current_time: Current time string for timestamp replacement

        Returns:
            True if successful, False otherwise
        """
        try:
            log_paths = log_path if isinstance(log_path, (list, tuple, set)) else [log_path]
            # Update progress if task_id is available
            if self.task_id:
                task_manager.update_task_progress(self.task_id, f"Collecting local logs for {component_name}...")

            actual_paths = []
            for path in log_paths:
                # Replace timestamp placeholder if present
                if '{timestamp}' in path:
                    base_path = path.replace('{timestamp}', '*')
                    matching_dirs = glob.glob(base_path)

                    if not matching_dirs:
                        logger.warning(f"No directories found matching pattern: {base_path}")
                        continue

                    # Use the most recent directory (assuming timestamp sorting)
                    actual_log_path = sorted(matching_dirs)[-1]
                    logger.info(f"Using most recent log directory: {actual_log_path}")
                else:
                    actual_log_path = path

                if not os.path.exists(actual_log_path):
                    logger.warning(f"Local log path does not exist: {actual_log_path}")
                    continue

                actual_paths.append(actual_log_path)

            if not actual_paths:
                return False
            path_summary = ','.join(actual_paths)

            # Create component directory in temp directory
            temp_dir = self._create_temp_directory()
            component_dir = os.path.join(temp_dir, component_name)
            os.makedirs(component_dir, exist_ok=True)

            files_copied = 0
            mandatory_copied = 0
            total_files = 0

            for actual_log_path in actual_paths:
                files_to_copy = []
                for root, dirs, files in os.walk(actual_log_path):
                    for file in files:
                        src_file = os.path.join(root, file)
                        rel_path = os.path.relpath(src_file, actual_log_path)
                        files_to_copy.append((src_file, rel_path))

                total_files += len(files_to_copy)
                path_tag = os.path.basename(actual_log_path.rstrip(os.sep)) or component_name
                target_base_dir = os.path.join(component_dir, path_tag)

                mandatory_exts = ('.dict', '.json')
                mandatory_files = [item for item in files_to_copy if item[0].lower().endswith(mandatory_exts)]
                other_files = [item for item in files_to_copy if item not in mandatory_files]

                for src_file, rel_path in mandatory_files:
                    dst_file = os.path.join(target_base_dir, rel_path)
                    dst_dir = os.path.dirname(dst_file)
                    os.makedirs(dst_dir, exist_ok=True)
                    shutil.copy2(src_file, dst_file)
                    files_copied += 1
                    mandatory_copied += 1
                    if self.task_id and files_copied % 10 == 0:
                        progress_msg = f"Copying local files for {component_name}: {files_copied}/{total_files}"
                        task_manager.update_task_progress(self.task_id, progress_msg)

                for src_file, rel_path in other_files:
                    dst_file = os.path.join(target_base_dir, rel_path)
                    dst_dir = os.path.dirname(dst_file)
                    os.makedirs(dst_dir, exist_ok=True)
                    shutil.copy2(src_file, dst_file)
                    files_copied += 1
                    if self.task_id and files_copied % 10 == 0:
                        progress_msg = f"Copying local files for {component_name}: {files_copied}/{total_files}"
                        task_manager.update_task_progress(self.task_id, progress_msg)

            logger.info(f"Collected {files_copied} files from {component_name} (local: {path_summary})")
            if self.SOFTWARE_COMPONENTS.get(component_name, {}).get('type') == 'stack' and mandatory_copied == 0:
                logger.warning(f"No mandatory .dict or .json files found for {component_name} at {path_summary}")
            self.collected_logs.append({
                'component': component_name,
                'location': 'local',
                'path': path_summary,
                'files_count': files_copied,
                'mandatory_files_copied': mandatory_copied
            })

            return files_copied > 0

        except Exception as e:
            logger.error(f"Error collecting local logs for {component_name}: {str(e)}")
            return False

    def _collect_remote_logs(self, ip_address: str, log_path: Union[str, List[str]], component_name: str, current_time: str) -> bool:
        """
        Collect logs from remote host via SFTP

        Args:
            ip_address: IP address of remote host
            log_path: Path (or list of paths) to log directories on remote host
            component_name: Name of the component
            current_time: Current time string for timestamp replacement

        Returns:
            True if successful, False otherwise
        """
        ssh_client = None
        sftp_client = None

        try:
            # Update progress if task_id is available
            if self.task_id:
                task_manager.update_task_progress(self.task_id, f"Connecting to {ip_address} for {component_name}...")

            # Establish SFTP connection
            ssh_client, sftp_client = self._create_sftp_connection(ip_address)

            log_paths = log_path if isinstance(log_path, (list, tuple, set)) else [log_path]

            # Create component directory in temp directory
            temp_dir = self._create_temp_directory()
            component_dir = os.path.join(temp_dir, component_name)
            os.makedirs(component_dir, exist_ok=True)

            total_files_downloaded = 0
            actual_paths_used = []

            for path in log_paths:
                # Handle timestamp patterns in path
                if '{timestamp}' in path:
                    matching_dirs = self._find_timestamped_directories(sftp_client, path)
                    if not matching_dirs:
                        logger.warning(f"No directories found matching pattern: {path}")
                        continue
                    actual_log_path = sorted(matching_dirs)[-1]
                    logger.info(f"Using most recent remote log directory: {actual_log_path}")
                else:
                    actual_log_path = path

                # Check if remote path exists
                try:
                    sftp_client.stat(actual_log_path)
                except FileNotFoundError:
                    logger.warning(f"Remote log path does not exist: {actual_log_path}")
                    continue

                # Update progress
                if self.task_id:
                    task_manager.update_task_progress(self.task_id, f"Downloading files from {ip_address}:{actual_log_path} for {component_name}...")

                path_tag = os.path.basename(actual_log_path.rstrip('/')) or component_name
                target_dir = os.path.join(component_dir, path_tag)
                os.makedirs(target_dir, exist_ok=True)

                files_downloaded = self._download_directory_recursive(sftp_client, actual_log_path, target_dir, component_name)
                total_files_downloaded += files_downloaded
                actual_paths_used.append(actual_log_path)
                logger.info(f"Collected {files_downloaded} files from {component_name} (remote: {ip_address}:{actual_log_path})")

            mandatory_copied = 0
            for root, dirs, files in os.walk(component_dir):
                for f in files:
                    fn = f.lower()
                    if fn.endswith('.dict') or fn.endswith('.json'):
                        mandatory_copied += 1

            path_summary = ','.join(actual_paths_used) if actual_paths_used else ','.join(log_paths)
            if self.SOFTWARE_COMPONENTS.get(component_name, {}).get('type') == 'stack' and mandatory_copied == 0:
                logger.warning(f"No mandatory .dict or .json files found for {component_name} at {ip_address}:{path_summary}")
            self.collected_logs.append({
                'component': component_name,
                'location': 'remote',
                'ip': ip_address,
                'path': path_summary,
                'files_count': total_files_downloaded,
                'mandatory_files_copied': mandatory_copied
            })

            return total_files_downloaded > 0

        except Exception as e:
            logger.error(f"Error collecting remote logs for {component_name} from {ip_address}: {str(e)}")
            return False
        finally:
            # Clean up connections
            if sftp_client:
                sftp_client.close()
            if ssh_client:
                ssh_client.close()

    def _download_directory_recursive(self, sftp_client: paramiko.SFTPClient, remote_dir: str, local_dir: str, component_name: str = None) -> int:
        """
        Recursively download directory from remote host

        Args:
            sftp_client: SFTP client
            remote_dir: Remote directory path
            local_dir: Local directory path
            component_name: Component name for progress tracking

        Returns:
            Number of files downloaded
        """
        files_downloaded = 0

        try:
            # List remote directory contents
            entries = sftp_client.listdir_attr(remote_dir)

            files_entries = []
            dirs_entries = []
            for entry in entries:
                if entry.st_mode and (entry.st_mode & 0o040000):
                    dirs_entries.append(entry)
                else:
                    files_entries.append(entry)

            mandatory_files = [e for e in files_entries if e.filename.lower().endswith(('.dict', '.json'))]
            other_files = [e for e in files_entries if e not in mandatory_files]

            for entry in mandatory_files:
                remote_path = os.path.join(remote_dir, entry.filename)
                local_path = os.path.join(local_dir, entry.filename)
                sftp_client.get(remote_path, local_path)
                files_downloaded += 1
                logger.debug(f"Downloaded: {remote_path} -> {local_path}")
                if self.task_id and component_name and files_downloaded % 5 == 0:
                    progress_msg = f"Downloaded {files_downloaded} files for {component_name}"
                    task_manager.update_task_progress(self.task_id, progress_msg)

            for entry in other_files:
                remote_path = os.path.join(remote_dir, entry.filename)
                local_path = os.path.join(local_dir, entry.filename)
                sftp_client.get(remote_path, local_path)
                files_downloaded += 1
                logger.debug(f"Downloaded: {remote_path} -> {local_path}")
                if self.task_id and component_name and files_downloaded % 5 == 0:
                    progress_msg = f"Downloaded {files_downloaded} files for {component_name}"
                    task_manager.update_task_progress(self.task_id, progress_msg)

            for entry in dirs_entries:
                remote_path = os.path.join(remote_dir, entry.filename)
                local_path = os.path.join(local_dir, entry.filename)
                os.makedirs(local_path, exist_ok=True)
                files_downloaded += self._download_directory_recursive(sftp_client, remote_path, local_path, component_name)

        except Exception as e:
            logger.error(f"Error downloading directory {remote_dir}: {str(e)}")

        return files_downloaded

    def _collect_system_info(self) -> Dict:
        """
        Collect Linux system information snapshot

        Returns:
            Dictionary containing system information
        """
        system_info = {}
        if __package__ and runtime_settings.desktop():
            commands = {
                "hostname": "hostname",
                "system": "uname -s",
                "release": "uname -r",
                "machine": "uname -m",
                "uptime": "uptime -p",
                "cpu_count": "nproc",
                "memory_info": "free -h",
                "disk_usage": "df -h",
                "network_interfaces": "ip addr show",
                "kernel_info": "uname -a",
                "load_average": "cat /proc/loadavg",
                "release_info": "cat /etc/release",
            }
            try:
                with board_access.connect_ssh(board_access.main_board_host()) as client:
                    for name, command in commands.items():
                        with client.exec_command(command, timeout=5)[1] as output:
                            value = output.read(16384).decode("utf-8", errors="replace").strip()
                            if value:
                                system_info[name] = value
            except Exception as e:
                logger.warning("Error collecting board system information: %s", e)
            return system_info

        try:
            # Basic system information
            system_info['hostname'] = socket.gethostname()
            system_info['platform'] = platform.platform()
            system_info['system'] = platform.system()
            system_info['release'] = platform.release()
            system_info['version'] = platform.version()
            system_info['machine'] = platform.machine()
            system_info['processor'] = platform.processor()

            # Python version
            system_info['python_version'] = platform.python_version()

            # Uptime
            try:
                result = subprocess.run(['uptime', '-p'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['uptime'] = result.stdout.strip()
            except Exception:
                pass

            # CPU information
            try:
                result = subprocess.run(['nproc'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['cpu_count'] = result.stdout.strip()
            except Exception:
                pass

            # Memory information
            try:
                result = subprocess.run(['free', '-h'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['memory_info'] = result.stdout.strip()
            except Exception:
                pass

            # Disk usage
            try:
                result = subprocess.run(['df', '-h'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['disk_usage'] = result.stdout.strip()
            except Exception:
                pass

            # Network interfaces
            try:
                result = subprocess.run(['ip', 'addr', 'show'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['network_interfaces'] = result.stdout.strip()
            except Exception:
                pass

            # Kernel version
            try:
                result = subprocess.run(['uname', '-a'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['kernel_info'] = result.stdout.strip()
            except Exception:
                pass

            # System load average
            try:
                result = subprocess.run(['cat', '/proc/loadavg'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['load_average'] = result.stdout.strip()
            except Exception:
                pass

            # System release information
            try:
                result = subprocess.run(['cat', '/etc/release'], capture_output=True, text=True, timeout=5)
                if result.returncode == 0:
                    system_info['release_info'] = result.stdout.strip()
            except Exception:
                pass

            logger.info("Collected system information snapshot")

        except Exception as e:
            logger.warning(f"Error collecting system info: {str(e)}")

        return system_info

    def _collect_version_info(self) -> Dict:
        """
        Collect GNB system component version information from /opt/running_versions

        Returns:
            Dictionary containing version information
        """
        if __package__ and runtime_settings.desktop():
            return version_info.get_version_info()
        result = {}

        try:
            version_file_path = '/opt/running_versions'

            if not os.path.exists(version_file_path):
                logger.warning(f"Version file not found: {version_file_path}")
                result['status'] = 'unavailable'
                result['message'] = 'Version file does not exist'
                return result

            # Read the entire file content
            with open(version_file_path, 'r', encoding='utf-8') as f:
                version_content = f.read()

            result['status'] = 'available'
            result['raw_content'] = version_content

            logger.info(f"Successfully read version information from {version_file_path}")

        except Exception as e:
            logger.warning(f"Error reading version info from /opt/running_versions: {str(e)}")
            result['status'] = 'error'
            result['error_message'] = str(e)

        return result

    def _create_archive(self, current_time: str, output_dir: str,
                       issue_description: str, environment_info: str, service_name: str) -> Optional[str]:
        """
        Create compressed archive of collected logs with metadata

        Args:
            current_time: Current time string for filename
            output_dir: Directory to save the archive
            issue_description: Brief description of the issue
            environment_info: Environment information
            service_name: Service or tester name

        Returns:
            Path to created archive, or None if failed
        """
        try:
            # Update progress
            if self.task_id:
                task_manager.update_task_progress(self.task_id, "Creating archive...")

            if not self.temp_dir or not os.path.exists(self.temp_dir):
                logger.error("No logs collected to archive")
                return None

            if self.expected_name_components:
                name_parts = sorted(set([c.lower() for c in self.expected_name_components]))
            else:
                collected_components = [log['component'] for log in self.collected_logs]
                name_parts = sorted([component.lower() for component in collected_components])

            if not name_parts:
                name_parts.append('logs')

            # Create filename with timestamp
            timestamp = datetime.strptime(current_time, '%Y-%m-%d %H:%M:%S').strftime('%Y%m%d%H%M%S')
            filename = f"{'_'.join(name_parts)}_{timestamp}.tgz"

            # Update progress
            if self.task_id:
                task_manager.update_task_progress(self.task_id, "Generating metadata...")

            # Collect system information
            system_info = self._collect_system_info()

            # Collect version information
            version_info = self._collect_version_info()

            # Generate metadata.json
            # 说明：日志归属完全由 project_code（项目）决定，不再按 oam/stack 日志类型硬编码归类。
            # AIService 上传接口以 project_code 表单字段为准；这里将其写入 metadata.json，
            # 供日志平台在上传时透传，保证 Client 端与 AIService 端一致。
            metadata = {
                "collection_info": {
                    "collection_timestamp": current_time,
                    "collection_datetime": datetime.strptime(current_time, '%Y-%m-%d %H:%M:%S').isoformat(),
                    "archive_filename": filename,
                    "archive_format": "tgz",
                    "project_code": self.project_code
                },
                "project_code": self.project_code,
                "issue_info": {
                    "issue_description": issue_description,
                    "environment_info": environment_info,
                    "service_name": service_name
                },
                "log_components": [
                    {
                        "component_name": log['component'],
                        "component_type": self.SOFTWARE_COMPONENTS.get(log['component'], {}).get('type', 'unknown'),
                        "location_type": log['location'],
                        "ip_address": log.get('ip', 'localhost'),
                        "log_path": log['path'],
                        "files_count": log['files_count']
                    }
                    for log in self.collected_logs
                ],
                "statistics": {
                    "total_components": len(self.collected_logs),
                    "total_files": sum(log['files_count'] for log in self.collected_logs),
                    "local_components": len([log for log in self.collected_logs if log['location'] == 'local']),
                    "remote_components": len([log for log in self.collected_logs if log['location'] == 'remote'])
                },
                "system_info": system_info,
                "version_info": version_info
            }

            # Save metadata.json to temp directory
            metadata_path = os.path.join(self.temp_dir, 'metadata.json')
            with open(metadata_path, 'w', encoding='utf-8') as f:
                json.dump(metadata, f, indent=2, ensure_ascii=False)

            logger.info(f"Generated metadata.json with {len(self.collected_logs)} components")

            # Ensure output directory exists
            os.makedirs(output_dir, exist_ok=True)

            # Update progress
            if self.task_id:
                task_manager.update_task_progress(self.task_id, "Compressing files...")

            # Create archive
            archive_path = os.path.join(output_dir, filename)
            with tarfile.open(archive_path, 'w:gz') as tar:
                # Add all collected logs to archive
                for item in os.listdir(self.temp_dir):
                    item_path = os.path.join(self.temp_dir, item)
                    tar.add(item_path, arcname=item)

            # Get archive size
            archive_size = os.path.getsize(archive_path)
            archive_size_mb = archive_size / (1024 * 1024)

            logger.info(f"Created archive: {archive_path} ({archive_size_mb:.2f} MB)")

            # Update progress
            if self.task_id:
                task_manager.update_task_progress(self.task_id, f"Archive created: {filename} ({archive_size_mb:.2f} MB)")

            return archive_path

        except Exception as e:
            logger.error(f"Error creating archive: {str(e)}")
            return None

    def collect_logs_by_hardware(self, hardware_list: List[str], current_time: str,
                                issue_description: str, environment_info: str, service_name: str,
                                output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs') -> Dict:
        """
        Collect logs by hardware board

        Args:
            hardware_list: List of hardware board names (e.g., ['BPO1-D2000_1', 'BPO3-D2000_1'])
            current_time: Current time string (format: 'YYYY-MM-DD HH:MM:SS')
            issue_description: Brief description of the issue (问题简述)
            environment_info: Environment information where logs are generated (环境信息)
            service_name: Service or tester name (服务名称)
            output_dir: Output directory for archive

        Returns:
            Dictionary with collection results
        """
        try:
            logger.info(f"Starting log collection for hardware: {hardware_list}")

            # Reset collection state
            self.collected_logs = []
            self._cleanup_temp_directory()
            requested_components = []
            for hardware in hardware_list:
                if hardware in self.HARDWARE_TO_SOFTWARE:
                    requested_components.extend(self.HARDWARE_TO_SOFTWARE[hardware])
            self.expected_name_components = requested_components

            # Collect logs for each hardware board
            for hardware in hardware_list:
                if hardware not in self.HARDWARE_TO_SOFTWARE:
                    logger.warning(f"Unknown hardware board: {hardware}")
                    continue

                logger.info(f"Collecting logs for hardware board: {hardware}")

                # Get software components for this hardware
                software_components = self.HARDWARE_TO_SOFTWARE[hardware]

                for component in software_components:
                    if component not in self.SOFTWARE_COMPONENTS:
                        logger.warning(f"Unknown software component: {component}")
                        continue

                    comp_info = self.SOFTWARE_COMPONENTS[component]

                    if comp_info['location'] == 'local':
                        self._collect_local_logs(comp_info['log_path'], component, current_time)
                    else:
                        self._collect_remote_logs(comp_info['ip'], comp_info['log_path'], component, current_time)

            # Create archive with metadata
            archive_path = self._create_archive(current_time, output_dir, issue_description, environment_info, service_name)

            # Prepare result
            result = {
                'status': 'success' if archive_path else 'partial_success',
                'archive_path': archive_path,
                'collected_logs': self.collected_logs,
                'total_components': len(self.collected_logs),
                'timestamp': current_time
            }

            if not archive_path:
                result['status'] = 'error'
                result['message'] = 'Failed to create archive'

            return result

        except Exception as e:
            logger.error(f"Error in collect_logs_by_hardware: {str(e)}")
            return {
                'status': 'error',
                'message': str(e),
                'collected_logs': self.collected_logs,
                'timestamp': current_time
            }
        finally:
            self._cleanup_temp_directory()

    def collect_logs_by_software(self, software_list: List[str], current_time: str,
                                issue_description: str, environment_info: str, service_name: str,
                                output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs') -> Dict:
        """
        Collect logs by software component

        Args:
            software_list: List of software component names (e.g., ['STACK_CUCP', 'STACK_CUUP', 'DU_OAM'])
            current_time: Current time string (format: 'YYYY-MM-DD HH:MM:SS')
            issue_description: Brief description of the issue (问题简述)
            environment_info: Environment information where logs are generated (环境信息)
            service_name: Service or tester name (服务名称)
            output_dir: Output directory for archive

        Returns:
            Dictionary with collection results
        """
        try:
            logger.info(f"Starting log collection for software: {software_list}")

            # Reset collection state
            self.collected_logs = []
            self._cleanup_temp_directory()
            self.expected_name_components = software_list

            # Collect logs for each software component
            for component in software_list:
                if component not in self.SOFTWARE_COMPONENTS:
                    logger.warning(f"Unknown software component: {component}")
                    continue

                logger.info(f"Collecting logs for software component: {component}")

                comp_info = self.SOFTWARE_COMPONENTS[component]

                if comp_info['location'] == 'local':
                    self._collect_local_logs(comp_info['log_path'], component, current_time)
                else:
                    self._collect_remote_logs(comp_info['ip'], comp_info['log_path'], component, current_time)

            # Create archive with metadata
            archive_path = self._create_archive(current_time, output_dir, issue_description, environment_info, service_name)

            # Prepare result
            result = {
                'status': 'success' if archive_path else 'partial_success',
                'archive_path': archive_path,
                'collected_logs': self.collected_logs,
                'total_components': len(self.collected_logs),
                'timestamp': current_time
            }

            if not archive_path:
                result['status'] = 'error'
                result['message'] = 'Failed to create archive'

            return result

        except Exception as e:
            logger.error(f"Error in collect_logs_by_software: {str(e)}")
            return {
                'status': 'error',
                'message': str(e),
                'collected_logs': self.collected_logs,
                'timestamp': current_time
            }
        finally:
            self._cleanup_temp_directory()

    def collect_all_logs(self, current_time: str, issue_description: str, environment_info: str, service_name: str,
                        output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs') -> Dict:
        """
        Collect all available logs

        Args:
            current_time: Current time string (format: 'YYYY-MM-DD HH:MM:SS')
            issue_description: Brief description of the issue
            environment_info: Environment information
            service_name: Service or tester name
            output_dir: Output directory for archive

        Returns:
            Dictionary with collection results
        """
        all_software = list(self.SOFTWARE_COMPONENTS.keys())
        return self.collect_logs_by_software(all_software, current_time, issue_description, environment_info, service_name, output_dir)

    def get_available_components(self) -> Dict:
        """
        Get information about available hardware and software components

        Returns:
            Dictionary with available components information
        """
        return {
            'hardware_boards': list(self.HARDWARE_MAPPING.keys()),
            'software_components': list(self.SOFTWARE_COMPONENTS.keys()),
            'hardware_to_software_mapping': self.HARDWARE_TO_SOFTWARE,
            'software_details': self.SOFTWARE_COMPONENTS
        }


# Convenience functions for MCP integration
def collect_logs_by_hardware(hardware_list: List[str], current_time: str,
                           issue_description: str, environment_info: str, service_name: str,
                           sftp_username: str = None, sftp_password: str = None,
                           output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs',
                           project_code: str = LogCollector.DEFAULT_PROJECT_CODE) -> Dict:
    """
    Collect logs by hardware board (convenience function for MCP)

    Args:
        hardware_list: List of hardware board names
        current_time: Current time string (format: 'YYYY-MM-DD HH:MM:SS')
        issue_description: Brief description of the issue
        environment_info: Environment information
        service_name: Service or tester name
        sftp_username: SFTP username
        sftp_password: SFTP password
        output_dir: Output directory for archive
        project_code: Project the logs belong to (写入 metadata.json，上传时以此归类)

    Returns:
        Dictionary with collection results
    """
    collector = LogCollector(sftp_username, sftp_password, project_code=project_code)
    return collector.collect_logs_by_hardware(hardware_list, current_time, issue_description, environment_info, service_name, output_dir)


def collect_logs_by_software(software_list: List[str], current_time: str,
                           issue_description: str, environment_info: str, service_name: str,
                           sftp_username: str = None, sftp_password: str = None,
                           output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs',
                           project_code: str = LogCollector.DEFAULT_PROJECT_CODE) -> Dict:
    """
    Collect logs by software component (convenience function for MCP)

    Args:
        software_list: List of software component names
        current_time: Current time string (format: 'YYYY-MM-DD HH:MM:SS')
        issue_description: Brief description of the issue
        environment_info: Environment information
        service_name: Service or tester name
        sftp_username: SFTP username
        sftp_password: SFTP password
        output_dir: Output directory for archive
        project_code: Project the logs belong to (写入 metadata.json，上传时以此归类)

    Returns:
        Dictionary with collection results
    """
    collector = LogCollector(sftp_username, sftp_password, project_code=project_code)
    return collector.collect_logs_by_software(software_list, current_time, issue_description, environment_info, service_name, output_dir)


def collect_all_logs(current_time: str, issue_description: str, environment_info: str, service_name: str,
                    sftp_username: str = None, sftp_password: str = None,
                    output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs',
                    project_code: str = LogCollector.DEFAULT_PROJECT_CODE) -> Dict:
    """
    Collect all available logs (convenience function for MCP)

    Args:
        current_time: Current time string (format: 'YYYY-MM-DD HH:MM:SS')
        issue_description: Brief description of the issue
        environment_info: Environment information
        service_name: Service or tester name
        sftp_username: SFTP username
        sftp_password: SFTP password
        output_dir: Output directory for archive
        project_code: Project the logs belong to (写入 metadata.json，上传时以此归类)

    Returns:
        Dictionary with collection results
    """
    collector = LogCollector(sftp_username, sftp_password, project_code=project_code)
    return collector.collect_all_logs(current_time, issue_description, environment_info, service_name, output_dir)


def get_available_components() -> Dict:
    """
    Get available hardware and software components

    Returns:
        Dictionary containing available components
    """
    collector = LogCollector()
    return collector.get_available_components()

# Asynchronous versions of log collection functions
def collect_logs_by_hardware_async(hardware_list: List[str], current_time: str,
                                 issue_description: str, environment_info: str, service_name: str,
                                 sftp_username: str = None, sftp_password: str = None,
                                 output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs',
                                 timeout_minutes: int = 30,
                                 project_code: str = LogCollector.DEFAULT_PROJECT_CODE) -> Dict:
    """
    Asynchronously collect logs by hardware board

    Args:
        hardware_list: List of hardware board names
        current_time: Current time string
        issue_description: Brief description of the issue
        environment_info: Environment information
        service_name: Service or tester name
        sftp_username: SFTP username
        sftp_password: SFTP password
        output_dir: Output directory for archive
        timeout_minutes: Task timeout in minutes (default: 30)
        project_code: Project the logs belong to (写入 metadata.json，上传时以此归类)

    Returns:
        Dictionary with task_id and status message
    """
    try:
        # Create task with timeout
        timeout_seconds = timeout_minutes * 60
        task_id = task_manager.create_task("collect_logs_by_hardware", {
            "hardware_list": hardware_list,
            "current_time": current_time,
            "issue_description": issue_description,
            "environment_info": environment_info,
            "service_name": service_name,
            "sftp_username": sftp_username,
            "sftp_password": sftp_password,
            "output_dir": output_dir,
            "project_code": project_code
        }, timeout_seconds)

        # Submit task to thread pool
        def _collect_task():
            collector = LogCollector(sftp_username, sftp_password, task_id, project_code=project_code)
            return collector.collect_logs_by_hardware(
                hardware_list, current_time, issue_description,
                environment_info, service_name, output_dir
            )

        task_manager.submit_task(task_id, _collect_task)

        # Predict expected filename
        collector = LogCollector()
        # Convert hardware list to software components
        software_components = []
        for hardware in hardware_list:
            if hardware in collector.HARDWARE_TO_SOFTWARE:
                software_components.extend(collector.HARDWARE_TO_SOFTWARE[hardware])

        expected_filename = collector._predict_filename(software_components, current_time, output_dir)

        return {
            "success": True,
            "task_id": task_id,
            "message": f"日志收集任务已启动（超时时间：{timeout_minutes}分钟）。可在日志平台通过文件名检索：{expected_filename}",
            "status": "running",
            "timeout_minutes": timeout_minutes,
            "expected_filename": expected_filename
        }
    except RuntimeError as e:
        # Handle concurrent collection conflict
        logger.warning(f"Log collection rejected due to concurrent task: {str(e)}")
        return {
            "success": False,
            "task_id": None,
            "message": f"日志收集请求被拒绝：{str(e)}",
            "error": str(e),
            "status": "rejected"
        }

def collect_logs_by_software_async(software_list: List[str], current_time: str,
                                 issue_description: str, environment_info: str, service_name: str,
                                 sftp_username: str = None, sftp_password: str = None,
                                 output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs',
                                 timeout_minutes: int = 30,
                                 project_code: str = LogCollector.DEFAULT_PROJECT_CODE) -> Dict:
    """
    Asynchronously collect logs by software component

    Args:
        software_list: List of software component names
        current_time: Current time string
        issue_description: Brief description of the issue
        environment_info: Environment information
        service_name: Service or tester name
        sftp_username: SFTP username
        sftp_password: SFTP password
        output_dir: Output directory for archive
        timeout_minutes: Task timeout in minutes (default: 30)
        project_code: Project the logs belong to (写入 metadata.json，上传时以此归类)

    Returns:
        Dictionary with task_id and status message
    """
    try:
        # Create task with timeout
        timeout_seconds = timeout_minutes * 60
        task_id = task_manager.create_task("collect_logs_by_software", {
            "software_list": software_list,
            "current_time": current_time,
            "issue_description": issue_description,
            "environment_info": environment_info,
            "service_name": service_name,
            "sftp_username": sftp_username,
            "sftp_password": sftp_password,
            "output_dir": output_dir,
            "project_code": project_code
        }, timeout_seconds)

        # Submit task to thread pool
        def _collect_task():
            collector = LogCollector(sftp_username, sftp_password, task_id, project_code=project_code)
            return collector.collect_logs_by_software(
                software_list, current_time, issue_description,
                environment_info, service_name, output_dir
            )

        task_manager.submit_task(task_id, _collect_task)

        # Predict expected filename
        collector = LogCollector()
        expected_filename = collector._predict_filename(software_list, current_time, output_dir)

        return {
            "success": True,
            "task_id": task_id,
            "message": f"日志收集任务已启动（超时时间：{timeout_minutes}分钟）。可在日志平台通过文件名检索：{expected_filename}",
            "status": "running",
            "timeout_minutes": timeout_minutes,
            "expected_filename": expected_filename
        }
    except RuntimeError as e:
        # Handle concurrent collection conflict
        logger.warning(f"Log collection rejected due to concurrent task: {str(e)}")
        return {
            "success": False,
            "task_id": None,
            "message": f"日志收集请求被拒绝：{str(e)}",
            "error": str(e),
            "status": "rejected"
        }

def collect_all_logs_async(current_time: str, issue_description: str, environment_info: str, service_name: str,
                         sftp_username: str = None, sftp_password: str = None,
                         output_dir: str = '/opt/soft/Satellite_McpServer/ftp_data/logs',
                         timeout_minutes: int = 30,
                         project_code: str = LogCollector.DEFAULT_PROJECT_CODE) -> Dict:
    """
    Asynchronously collect all available logs

    Args:
        current_time: Current time string
        issue_description: Brief description of the issue
        environment_info: Environment information
        service_name: Service or tester name
        sftp_username: SFTP username
        sftp_password: SFTP password
        output_dir: Output directory for archive
        timeout_minutes: Task timeout in minutes (default: 30)
        project_code: Project the logs belong to (写入 metadata.json，上传时以此归类)

    Returns:
        Dictionary with task_id and status message
    """
    try:
        # Create task with timeout
        timeout_seconds = timeout_minutes * 60
        task_id = task_manager.create_task("collect_all_logs", {
            "current_time": current_time,
            "issue_description": issue_description,
            "environment_info": environment_info,
            "service_name": service_name,
            "sftp_username": sftp_username,
            "sftp_password": sftp_password,
            "output_dir": output_dir,
            "project_code": project_code
        }, timeout_seconds)

        # Submit task to thread pool
        def _collect_task():
            collector = LogCollector(sftp_username, sftp_password, task_id, project_code=project_code)
            return collector.collect_all_logs(
                current_time, issue_description, environment_info, service_name, output_dir
            )

        task_manager.submit_task(task_id, _collect_task)

        # Predict expected filename
        collector = LogCollector()
        # Get all available software components
        all_components = list(collector.SOFTWARE_COMPONENTS.keys())
        expected_filename = collector._predict_filename(all_components, current_time, output_dir)

        return {
            "success": True,
            "task_id": task_id,
            "message": f"日志收集任务已启动（超时时间：{timeout_minutes}分钟）。可在日志平台通过文件名检索：{expected_filename}",
            "status": "running",
            "timeout_minutes": timeout_minutes,
            "expected_filename": expected_filename
        }
    except RuntimeError as e:
        # Handle concurrent collection conflict
        logger.warning(f"Log collection rejected due to concurrent task: {str(e)}")
        return {
            "success": False,
            "task_id": None,
            "message": f"日志收集请求被拒绝：{str(e)}",
            "error": str(e),
            "status": "rejected"
        }

def get_task_status(task_id: str) -> Dict:
    """
    Get the status of a log collection task

    Args:
        task_id: Task ID returned by async collection functions

    Returns:
        Dictionary containing task status and details
    """
    task_info = task_manager.get_task_status(task_id)
    if task_info is None:
        return {
            "success": False,
            "error": "Task not found",
            "task_id": task_id
        }

    return {
        "success": True,
        "task_id": task_id,
        "status": task_info["status"],
        "created_at": task_info["created_at"],
        "updated_at": task_info.get("completed_at", task_info["created_at"]),
        "current_step": task_info.get("current_step", ""),
        "completed_steps": task_info.get("completed_steps"),
        "total_steps": task_info.get("total_steps"),
        "result": task_info.get("result"),
        "error": task_info.get("error")
    }

def list_all_tasks() -> Dict:
    """
    List all tasks in the task manager

    Returns:
        Dictionary containing all tasks
    """
    all_tasks = {}
    with task_manager.lock:
         for task_id, task_info in task_manager.tasks.items():
             all_tasks[task_id] = {
                 "task_type": task_info["type"],
                 "status": task_info["status"].value,
                 "created_at": task_info["created_at"],
                 "updated_at": task_info.get("completed_at", task_info["created_at"]),
                 "current_step": task_info.get("current_step", ""),
                 "completed_steps": task_info.get("completed_steps"),
                 "total_steps": task_info.get("total_steps")
             }

    return {
        "success": True,
        "tasks": all_tasks,
        "total_count": len(all_tasks)
    }

if __name__ == '__main__':
    # Example usage
    import argparse

    parser = argparse.ArgumentParser(description='Collect logs from satellite base station system')
    parser.add_argument('--hardware', nargs='+', help='Hardware boards to collect logs from')
    parser.add_argument('--software', nargs='+', help='Software components to collect logs from')
    parser.add_argument('--all', action='store_true', help='Collect all available logs')
    parser.add_argument('--async-mode', action='store_true', help='Run collection asynchronously')
    parser.add_argument('--task-status', help='Get status of a specific task')
    parser.add_argument('--list-tasks', action='store_true', help='List all tasks')
    parser.add_argument('--current-time', help='Current time (YYYY-MM-DD HH:MM:SS)')
    parser.add_argument('--issue-description', help='Brief description of the issue')
    parser.add_argument('--environment-info', help='Environment information')
    parser.add_argument('--service-name', help='Service or tester name')
    parser.add_argument('--output-dir', default='/opt/soft/Satellite_McpServer/ftp_data/logs', help='Output directory')
    parser.add_argument('--sftp-username', default='root', help='SFTP username')
    parser.add_argument('--sftp-password', default='root', help='SFTP password')
    parser.add_argument('--project-code', default=LogCollector.DEFAULT_PROJECT_CODE,
                        help='Project code the logs belong to (written to metadata.json)')
    parser.add_argument('--list-components', action='store_true', help='List available components')

    args = parser.parse_args()

    # Setup logging
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

    if args.list_components:
        components = get_available_components()
        print(json.dumps(components, indent=2))
        sys.exit(0)

    if args.task_status:
        status = get_task_status(args.task_status)
        print(json.dumps(status, indent=2))
        sys.exit(0)

    if args.list_tasks:
        tasks = list_all_tasks()
        print(json.dumps(tasks, indent=2))
        sys.exit(0)

    # Validate required arguments for log collection
    if not args.task_status and not args.list_tasks and not args.list_components:
        if not all([args.current_time, args.issue_description, args.environment_info, args.service_name]):
            print("Error: --current-time, --issue-description, --environment-info, and --service-name are required for log collection")
            parser.print_help()
            sys.exit(1)

    # Choose async or sync based on --async-mode flag
    if args.async_mode:
        if args.all:
            result = collect_all_logs_async(args.current_time, args.issue_description, args.environment_info, args.service_name, args.sftp_username, args.sftp_password, args.output_dir, project_code=args.project_code)
        elif args.hardware:
            result = collect_logs_by_hardware_async(args.hardware, args.current_time, args.issue_description, args.environment_info, args.service_name, args.sftp_username, args.sftp_password, args.output_dir, project_code=args.project_code)
        elif args.software:
            result = collect_logs_by_software_async(args.software, args.current_time, args.issue_description, args.environment_info, args.service_name, args.sftp_username, args.sftp_password, args.output_dir, project_code=args.project_code)
        else:
            parser.print_help()
            sys.exit(1)
    else:
        if args.all:
            result = collect_all_logs(args.current_time, args.issue_description, args.environment_info, args.service_name, args.sftp_username, args.sftp_password, args.output_dir, project_code=args.project_code)
        elif args.hardware:
            result = collect_logs_by_hardware(args.hardware, args.current_time, args.issue_description, args.environment_info, args.service_name, args.sftp_username, args.sftp_password, args.output_dir, project_code=args.project_code)
        elif args.software:
            result = collect_logs_by_software(args.software, args.current_time, args.issue_description, args.environment_info, args.service_name, args.sftp_username, args.sftp_password, args.output_dir, project_code=args.project_code)
        else:
            parser.print_help()
            sys.exit(1)

    print(json.dumps(result, indent=2))
