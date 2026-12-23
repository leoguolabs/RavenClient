"""LX10 tool handlers for the workstation stdio MCP."""

import asyncio
import json
import logging
import mimetypes
import os
import sys
import time
from typing import Any, Dict, List

from mcp.types import Resource, TextContent, Tool

from tools import (
    ephemeris,
    quaternion,
    navigation,
    file_recollection,
    file_priority,
    upgrade,
    upgrade_status,
    tod_broadcast,
    task_controller,
    ftp_server,
    ftp_request,
    ftp_result_query,
    log_collector,
    plm_test,
    plm_forward_test,
    version_info,
    role_process_admin,
    runtime_settings,
    board_access,
)


def reply_timeout(arguments):
    timeout = arguments.get("reply_timeout", 0)
    if type(timeout) not in (int, float) or not 0 <= timeout <= 300:
        raise ValueError("reply_timeout must be a number between 0 and 300 seconds")
    return timeout


def log_output_directory(arguments):
    path = arguments.get("output_dir")
    if not path or path == "/opt/soft/Satellite_McpServer/ftp_data/logs":
        return str(runtime_settings.data_path("ftp_data", "logs"))
    return path


def setup_logging():
    """Setup logging configuration with both file and console output"""
    # Create logs directory if it doesn't exist
    logs_dir = runtime_settings.data_path('logs')
    os.makedirs(logs_dir, exist_ok=True)

    # Configure root logger to capture all module logs
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)  # Set to DEBUG to capture all levels

    # Avoid duplicate handlers if already configured
    if root_logger.handlers:
        return logging.getLogger("lx10-mcp")

    # Create formatter
    formatter = logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # Console handler
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    # File handler with rotation
    from logging.handlers import RotatingFileHandler
    log_file = os.path.join(logs_dir, 'satellite_mcp_server.log')
    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=10*1024*1024,  # 10MB per file
        backupCount=5,          # Keep 5 backup files
        encoding='utf-8'
    )
    file_handler.setLevel(logging.INFO)
    file_handler.setFormatter(formatter)
    root_logger.addHandler(file_handler)

    # Also setup debug file handler
    debug_log_file = os.path.join(logs_dir, 'satellite_mcp_server_debug.log')
    debug_handler = RotatingFileHandler(
        debug_log_file,
        maxBytes=10*1024*1024,  # 10MB per file
        backupCount=3,          # Keep 3 backup files
        encoding='utf-8'
    )
    debug_handler.setLevel(logging.DEBUG)
    debug_handler.setFormatter(formatter)
    root_logger.addHandler(debug_handler)

    return logging.getLogger("lx10-mcp")

logger = setup_logging()

class Lx10ToolService:
    """Own the local task scheduler, FTP service, and device operations."""

    def __init__(self, *, probe: bool = False):
        self.task_controller = task_controller.task_controller
        self.role_process_admin = role_process_admin.RoleProcessAdmin(logger=logger)
        self._start_time = time.time()
        self.ftp_server = None
        if not probe:
            self.task_controller.preload_simulation_data_in_background()
            self.ftp_server = ftp_server.create_desktop_ftp_server()
            self._initialize_default_tasks()
            self.task_controller.load_scheduled_tasks_from_config()

    async def _execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> List[Dict[str, Any]]:
        tool_map = {
            'send_satellite_ephemeris': self._tool_send_satellite_ephemeris,
            'send_satellite_quaternion': self._tool_send_satellite_quaternion,
            'send_gnss_navigation_parameters': self._tool_send_gnss_navigation_parameters,
            'request_file_recollection': self._tool_request_file_recollection,
            'set_file_priority': self._tool_set_file_priority,
            'start_satellite_upgrade': self._tool_start_satellite_upgrade,
            'query_upgrade_status': self._tool_query_upgrade_status,
            'send_tod_broadcast': self._tool_send_tod_broadcast,
            'satellite_health_check': self._tool_satellite_health_check,
            'start_background_task': self._tool_start_background_task,
            'stop_background_task': self._tool_stop_background_task,
            'list_background_tasks': self._tool_list_background_tasks,
            'get_task_status': self._tool_get_task_status,
            'stop_all_background_tasks': self._tool_stop_all_background_tasks,
            'schedule_background_task': self._tool_schedule_background_task,
            'cancel_scheduled_task': self._tool_cancel_scheduled_task,
            'list_scheduled_tasks': self._tool_list_scheduled_tasks,
            'get_ftp_server_status': self._tool_get_ftp_server_status,
            'list_ftp_files': self._tool_list_ftp_files,
            'send_firmware_download_request': self._tool_send_firmware_download_request,
            'trigger_plm_send_file_test': self._tool_trigger_plm_send_file_test,
            'trigger_plm_forward_file_test': self._tool_trigger_plm_forward_file_test,
            'query_ftp_transfer_result': self._tool_query_ftp_transfer_result,
            'execute_python_code': self._tool_execute_python_code,
            'send_fading_slide_trigger_mode': self._tool_send_fading_slide_trigger_mode,
            'generate_lx10_config': self._tool_generate_lx10_config,
            'generate_lx10_config_custom_start': self._tool_generate_lx10_config_custom_start,
            'generate_lx10_config_custom_multi': self._tool_generate_lx10_config_custom_multi,
            'verify_lx10_config': self._tool_verify_lx10_config,
            'collect_logs_by_hardware_async': self._tool_collect_logs_by_hardware_async,
            'collect_logs_by_software_async': self._tool_collect_logs_by_software_async,
            'collect_all_logs_async': self._tool_collect_all_logs_async,
            'get_log_components_info': self._tool_get_log_components_info,
            'get_version_info': self._tool_get_version_info,
            'role_process_admin': self._tool_role_process_admin,
            'get_simulation_defaults': self._tool_get_simulation_defaults,
            'update_simulation_defaults': self._tool_update_simulation_defaults,
        }
        if tool_name not in tool_map:
            raise ValueError(f"Unknown tool: {tool_name}")
        result = await tool_map[tool_name](arguments)
        return [{"type": content.type, "text": content.text} for content in result]

    def _start_continuous_send(self, task_type, arguments):
        """Keep the stdio event loop available for stop, status and shutdown."""
        task_id = f"continuous_{task_type}"
        parameters = arguments.copy()
        if task_type == "ephemeris":
            parameters["data_source"] = "manual"
        if not self.task_controller.create_task(task_id, task_type, parameters, replace_stopped=True):
            raise ValueError(f"Stop the existing task {task_id} before starting it again")
        if not self.task_controller.start_task(task_id):
            raise ValueError(f"Could not start {task_id}, check the interval")
        return [TextContent(type="text", text=json.dumps({
            "status": "success", "task_id": task_id, "arguments": arguments,
            "message": "Continuous task started. Use stop_background_task to stop it.",
            "timestamp": time.time(),
        }))]

    async def _tool_send_satellite_ephemeris(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Send satellite ephemeris data to the base station payload"""
        try:
            # Process arguments to convert hex strings to bytes
            processed_args = arguments.copy()

            # Convert cell_id from hex string to bytes
            if 'cell_id' in processed_args and isinstance(processed_args['cell_id'], str):
                hex_str = processed_args['cell_id']
                processed_args['cell_id'] = bytes.fromhex(hex_str)

            # Convert semi_major_5bytes from hex string to bytes
            if 'semi_major_5bytes' in processed_args and isinstance(processed_args['semi_major_5bytes'], str):
                hex_str = processed_args['semi_major_5bytes']
                processed_args['semi_major_5bytes'] = bytes.fromhex(hex_str)

            if arguments.get("continuous_send"):
                return self._start_continuous_send("ephemeris", arguments)
            ephemeris.send_satellite_ephemeris(**processed_args)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': '星历数据发送成功',
                'arguments': arguments,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'星历数据发送失败: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_send_satellite_quaternion(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Send satellite quaternion attitude data"""
        try:
            if arguments.get("continuous_send"):
                return self._start_continuous_send("quaternion", arguments)
            quaternion.send_satellite_quaternion(**arguments)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': '四元数姿态数据发送成功',
                'arguments': arguments,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'四元数数据发送失败: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_request_file_recollection(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Request file recollection from satellite"""
        try:
            file_name = arguments.get('file_name', 'ExampleFileName1234567890ABCDEF')
            result = file_recollection.send_file_recollection_request(file_name=file_name)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success' if result else 'error',
                'message': f'File recollection request sent for: {file_name}',
                'file_name': file_name,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to request file recollection: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_set_file_priority(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Set file download priority configuration"""
        try:
            priorities = arguments.copy()
            if "file_type" in priorities or "priority_level" in priorities:
                file_type = priorities.pop("file_type", "data")
                level = priorities.pop("priority_level", 1)
                # The old schema used "data" as the default, with the default packet unchanged.
                field = "digital_process_log" if file_type == "data" else file_type
                if field not in file_priority.PRIORITY_FIELDS or field in priorities:
                    raise ValueError("Choose one unambiguous file priority field")
                priorities[field] = level
            for field in file_priority.PRIORITY_FIELDS:
                if field in priorities and (type(priorities[field]) is not int or not 1 <= priorities[field] <= 5):
                    raise ValueError(f"{field} must be an integer from 1 to 5")
            result = file_priority.send_file_priority_request(**priorities)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success' if result else 'error',
                'message': 'File priority configuration sent' if result else 'File priority request failed',
                'priorities': priorities,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to set file priority: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_start_satellite_upgrade(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Start satellite software upgrade process"""
        try:
            version = arguments.get('version', 'version_1.0_example_data')
            upgrade.send_start_upgrade(version=version)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': f'Upgrade request sent for version: {version}',
                'request_sent': True,
                'version': version,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to start upgrade: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_query_upgrade_status(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Optionally wait for the 340F status on the configured SMU reply port."""
        result = {"request_sent": False, "response_received": False, "upgrade_status": None}
        try:
            timeout = reply_timeout(arguments)
            if timeout:
                status = await asyncio.to_thread(upgrade_status.query_result, timeout)
                result.update(request_sent=True, response_received=True, upgrade_status=status,
                              status="success", message=f"基站重构状态为 {status['state']}，返回码 {status['result_code']}")
            elif upgrade_status.send_upgrade_status_query():
                result.update(request_sent=True, status="success", message="已发送升级状态查询，未等待基站应答")
            else:
                result.update(status="error", message="升级状态查询发送失败")
        except TimeoutError as error:
            result.update(status="error", request_sent=True, message=str(error))
        except (OSError, ValueError) as error:
            result.update(status="error", message=str(error))
        result["timestamp"] = time.time()
        return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]

    async def _tool_send_tod_broadcast(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Send Time of Date broadcast message"""
        try:
            # Map arguments to the correct parameter names
            processed_args = {}

            # Map cmd_id (optional)
            if 'cmd_id' in arguments:
                processed_args['cmd_id'] = arguments['cmd_id']

            # Map integer_seconds (optional, defaults to current time if None)
            if 'integer_seconds' in arguments:
                processed_args['integer_seconds'] = arguments['integer_seconds']

            # Map decimal_seconds (optional)
            if 'decimal_seconds' in arguments:
                processed_args['decimal_seconds'] = arguments['decimal_seconds']

            # Always set continuous_send to False for single tool calls
            processed_args['continuous_send'] = False

            # No interval parameter needed for single calls

            tod_broadcast.send_tod_broadcast(**processed_args)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': 'TOD broadcast sent successfully',
                'arguments': arguments,
                'processed_args': processed_args,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to send TOD broadcast: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_send_gnss_navigation_parameters(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Send GNSS navigation parameters"""
        try:
            if arguments.get("continuous_send"):
                return self._start_continuous_send("navigation", arguments)
            navigation.send_gnss_navigation_parameters(**arguments)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': 'GNSS导航电文参数发送成功',
                'arguments': arguments,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'GNSS导航电文参数发送失败: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_satellite_health_check(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Perform satellite communication health check"""
        try:
            host, port = runtime_settings.udp_target(
                ftp_result_query.UDP_SEND_PORT, "SMU", arguments.get("target_ip"), arguments.get("target_port")
            )
            response = await asyncio.to_thread(
                ftp_result_query.send_ftp_result_query_mcp, target_ip=host, target_port=port
            )
            reachable = response["data"]["response_received"]
            health_status = {
                "connectivity": {"status": "reachable" if reachable else "unreachable", "message": response["message"]},
                "target_ip": host, "target_port": port, "timestamp": time.time()
            }

            return [TextContent(type="text", text=json.dumps(health_status, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Health check failed: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_start_background_task(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Start a background task"""
        try:
            task_id = arguments.get('task_id')

            if not task_id:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_id is required',
                    'timestamp': time.time()
                }, indent=2))]

            replay = arguments.get("replay", False)
            if not isinstance(replay, bool):
                raise ValueError("replay must be a boolean")
            success = self.task_controller.start_task(task_id, replay=replay)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success' if success else 'error',
                'message': f'Background task {task_id} {"started" if success else "start failed"}',
                'task_id': task_id,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to start background task: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_stop_background_task(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Stop a background task"""
        try:
            task_id = arguments.get('task_id')

            if not task_id:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_id is required',
                    'timestamp': time.time()
                }, indent=2))]

            success = self.task_controller.stop_task(task_id)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success' if success else 'error',
                'message': f'Background task {task_id} {"stopped" if success else "stop failed"}',
                'task_id': task_id,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to stop background task: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_list_background_tasks(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """List all background tasks and their status"""
        logger.info("=== _tool_list_background_tasks: Starting function ===")
        try:
            logger.info("_tool_list_background_tasks: About to call self.task_controller.list_tasks()")
            logger.info(f"_tool_list_background_tasks: task_controller object: {self.task_controller}")
            logger.info(f"_tool_list_background_tasks: task_controller type: {type(self.task_controller)}")

            # Add timeout protection in case list_tasks() hangs
            import asyncio
            try:
                # Run the potentially blocking call in a thread pool with timeout
                loop = asyncio.get_event_loop()
                tasks = await asyncio.wait_for(
                    loop.run_in_executor(None, self.task_controller.list_tasks),
                    timeout=5.0  # 5 second timeout
                )
                logger.info(f"_tool_list_background_tasks: Successfully got tasks: {tasks}")
            except asyncio.TimeoutError:
                logger.error("_tool_list_background_tasks: TIMEOUT - list_tasks() call timed out after 5 seconds")
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Timeout: list_tasks() operation timed out after 5 seconds - possible deadlock',
                    'timestamp': time.time()
                }, indent=2))]

            logger.info(f"_tool_list_background_tasks: Task count: {len(tasks)}")
            logger.info(f"_tool_list_background_tasks: Task keys: {list(tasks.keys()) if tasks else 'No tasks'}")

            result = [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': f'Found {len(tasks)} background tasks',
                'tasks': tasks,
                'timestamp': time.time()
            }, indent=2))]

            logger.info("_tool_list_background_tasks: Successfully created result")
            return result

        except Exception as e:
            logger.error(f"_tool_list_background_tasks: Exception occurred: {str(e)}")
            logger.error(f"_tool_list_background_tasks: Exception type: {type(e)}")
            import traceback
            logger.error(f"_tool_list_background_tasks: Full traceback: {traceback.format_exc()}")

            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to list background tasks: {str(e)}',
                'error_type': str(type(e)),
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_get_task_status(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Get status of a specific background task"""
        logger.info("=== _tool_get_task_status: Starting function ===")
        try:
            task_id = arguments.get('task_id')
            logger.info(f"_tool_get_task_status: Requested task_id: {task_id}")

            if not task_id:
                logger.warning("_tool_get_task_status: No task_id provided")
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_id is required',
                    'timestamp': time.time()
                }, indent=2))]

            logger.info("_tool_get_task_status: About to call self.task_controller.get_task_status()")
            logger.info(f"_tool_get_task_status: task_controller object: {self.task_controller}")

            # Add timeout protection in case get_task_status() hangs
            import asyncio
            try:
                # Run the potentially blocking call in a thread pool with timeout
                loop = asyncio.get_event_loop()
                task_status = await asyncio.wait_for(
                    loop.run_in_executor(None, self.task_controller.get_task_status, task_id),
                    timeout=5.0  # 5 second timeout
                )
                logger.info(f"_tool_get_task_status: Successfully got task_status: {task_status}")
            except asyncio.TimeoutError:
                logger.error("_tool_get_task_status: TIMEOUT - get_task_status() call timed out after 5 seconds")
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Timeout: get_task_status({task_id}) operation timed out after 5 seconds - possible deadlock',
                    'timestamp': time.time()
                }, indent=2))]

            if task_status is None:
                log_task = log_collector.get_task_status(task_id)
                if log_task.get("success"):
                    return [TextContent(type="text", text=json.dumps({
                        "status": "success",
                        "task_status": log_task,
                        "timestamp": time.time(),
                    }, ensure_ascii=False))]
                logger.warning(f"_tool_get_task_status: Task {task_id} not found")
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Task {task_id} not found',
                    'timestamp': time.time()
                }, indent=2))]

            logger.info(f"_tool_get_task_status: Task status retrieved for {task_id}")
            result = [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': f'Task {task_id} status retrieved',
                'task_status': task_status,
                'timestamp': time.time()
            }, indent=2))]

            logger.info("_tool_get_task_status: Successfully created result")
            return result

        except Exception as e:
            logger.error(f"_tool_get_task_status: Exception occurred: {str(e)}")
            logger.error(f"_tool_get_task_status: Exception type: {type(e)}")
            import traceback
            logger.error(f"_tool_get_task_status: Full traceback: {traceback.format_exc()}")

            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to get task status: {str(e)}',
                'error_type': str(type(e)),
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_stop_all_background_tasks(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Stop all running background tasks"""
        try:
            stopped_count = self.task_controller.stop_all_tasks()

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': f'Stopped {stopped_count} background tasks',
                'stopped_count': stopped_count,
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to stop all background tasks: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_schedule_background_task(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Schedule a background task to start at a specific time"""
        try:
            from datetime import datetime

            task_id = arguments.get('task_id')
            task_type = arguments.get('task_type')
            scheduled_time_str = arguments.get('scheduled_time')
            parameters = arguments.get('parameters', {})

            if not task_id:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_id is required',
                    'timestamp': time.time()
                }, indent=2))]

            if not task_type:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_type is required',
                    'timestamp': time.time()
                }, indent=2))]

            if not scheduled_time_str:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'scheduled_time is required (ISO format: YYYY-MM-DDTHH:MM:SS)',
                    'timestamp': time.time()
                }, indent=2))]

            try:
                scheduled_time = datetime.fromisoformat(scheduled_time_str)
            except ValueError as e:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Invalid scheduled_time format: {str(e)}. Use ISO format: YYYY-MM-DDTHH:MM:SS',
                    'timestamp': time.time()
                }, indent=2))]

            if scheduled_time.timestamp() <= time.time():
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'scheduled_time must be in the future',
                    'timestamp': time.time()
                }, indent=2))]

            success = self.task_controller.schedule_task(task_id, task_type, parameters, scheduled_time)

            if success:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'success',
                    'message': f'Task {task_id} scheduled successfully',
                    'task_id': task_id,
                    'task_type': task_type,
                    'scheduled_time': scheduled_time_str,
                    'timestamp': time.time()
                }, indent=2))]
            else:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Failed to schedule task {task_id}',
                    'timestamp': time.time()
                }, indent=2))]

        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to schedule background task: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_cancel_scheduled_task(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Cancel a scheduled background task"""
        try:
            task_id = arguments.get('task_id')

            if not task_id:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_id is required',
                    'timestamp': time.time()
                }, indent=2))]

            success = self.task_controller.cancel_scheduled_task(task_id)

            if success:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'success',
                    'message': f'Scheduled task {task_id} cancelled successfully',
                    'task_id': task_id,
                    'timestamp': time.time()
                }, indent=2))]
            else:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Scheduled task {task_id} not found',
                    'timestamp': time.time()
                }, indent=2))]

        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to cancel scheduled task: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_list_scheduled_tasks(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """List all scheduled background tasks"""
        try:
            scheduled_tasks = self.task_controller.list_scheduled_tasks()

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': f'Found {len(scheduled_tasks)} scheduled tasks',
                'scheduled_tasks': scheduled_tasks,
                'timestamp': time.time()
            }, indent=2))]

        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to list scheduled tasks: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_send_firmware_download_request(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """The 01BF response only confirms whether the board accepted the notification."""
        result = {"request_sent": False, "response_received": False, "accepted": None}
        try:
            if not self.ftp_server:
                raise ValueError("Configure RAVEN_LX10_FTP_BIND_IP and the workstation FTP account first")
            file_path = arguments.get("file_path", "/firmware/update.bin")
            file_size = self.ftp_server.firmware_size(file_path, arguments.get("file_size"))
            result.update(file_type="0xFF (firmware)", file_path=file_path, file_size=file_size)
            code = await asyncio.to_thread(
                ftp_request.send_firmware_download_request, file_path, file_size, reply_timeout=reply_timeout(arguments)
            )
            result.update(request_sent=True, status="success",
                          message="已发送下载请求，请用 query_ftp_transfer_result 确认基站传输结果")
            if code is not None:
                result.update(response_received=True, accepted=code == 0, result_code=f"0x{code:02X}")
                if code != 0:
                    result.update(status="error", message="基站拒绝了下载请求")
        except TimeoutError as error:
            result.update(status="error", request_sent=True, message=f"{error}。受理状态未知，请先核对传输情况")
        except (OSError, ValueError) as error:
            result.update(status="error", message=f"重构包下载请求发送失败: {error}")
        result["timestamp"] = time.time()
        return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]

    async def _tool_trigger_plm_send_file_test(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Trigger OAM to send an existing local test file to PLM"""
        try:
            file_path = arguments.get('file_path')
            if not file_path:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': '缺少必要参数: file_path',
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            result = plm_test.trigger_plm_send_file(file_path=file_path)

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': '已发送PLM（载荷管理单元）测试发文件触发命令',
                'data': result,
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]
        except Exception as e:
            import traceback
            logger.error(f"Error in trigger_plm_send_file_test: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'PLM测试发文件触发失败: {str(e)}',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    async def _tool_trigger_plm_forward_file_test(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Simulate SMU instructing the baseband to forward a local file to PLM"""
        try:
            file_name = arguments.get('file_name')
            file_type = arguments.get('file_type', plm_forward_test.DEFAULT_FORWARD_FILE_TYPE)
            target_ip = arguments.get('target_ip')

            if isinstance(file_type, str):
                file_type = int(file_type, 0)

            result = plm_forward_test.trigger_plm_forward_file(
                file_name=file_name,
                file_type=file_type,
                target_ip=target_ip,
            )

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': '已模拟SMU向基带发送指令，触发基带向PLM（载荷管理单元）转发文件',
                'data': result,
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]
        except Exception as e:
            import traceback
            logger.error(f"Error in trigger_plm_forward_file_test: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'PLM转发文件触发失败: {str(e)}',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    async def _tool_list_ftp_files(self, arguments: Dict[str, Any]) -> List[TextContent]:
        try:
            if not self.ftp_server:
                raise ValueError("Workstation FTP is not configured")
            path = arguments.get("path", "/firmware")
            directory = self.ftp_server.resolve_path(path)
            entries = []
            for item in sorted(directory.iterdir()):
                if item.is_symlink() or item.name.startswith("."):
                    continue
                entries.append({
                    "file_path": f"{path.rstrip('/')}/{item.name}",
                    "is_directory": item.is_dir(),
                    "file_size": item.stat().st_size if item.is_file() else None,
                })
            result = {"status": "success", "running": self.ftp_server.running, "entries": entries}
        except (OSError, ValueError) as error:
            result = {"status": "error", "message": str(error)}
        return [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]

    async def _tool_get_ftp_server_status(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Get FTP server status"""
        try:
            if self.ftp_server:
                status = self.ftp_server.get_status()
                return [TextContent(type="text", text=json.dumps({
                    'status': 'success',
                    'message': 'FTP server status retrieved',
                    'ftp_server': status,
                    'timestamp': time.time()
                }, indent=2))]
            else:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'FTP server not initialized',
                    'timestamp': time.time()
                }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to get FTP server status: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_query_ftp_transfer_result(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Query FTP file transfer result with UDP response"""
        try:
            timeout = arguments.get('timeout', 5.0)
            verbose = arguments.get('verbose', False)

            # Send query and receive response
            result = await asyncio.to_thread(ftp_result_query.send_ftp_result_query_mcp, timeout, verbose)

            return [TextContent(type="text", text=json.dumps(result, indent=2))]

        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to query FTP transfer result: {str(e)}',
                'data': {
                    'query_sent': False,
                    'response_received': False,
                    'error_type': 'exception',
                    'ftp_status': None
                },
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_execute_python_code(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Execute a restricted workstation test script."""
        from tools import desktop_script

        result = await asyncio.to_thread(desktop_script.run, arguments, self._create_mcp_tools_interface())
        return [TextContent(type="text", text=json.dumps(result, indent=2, ensure_ascii=False))]

    async def _tool_send_fading_slide_trigger_mode(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Send FADing:SLIDe:TRIGger:MODE command to set multi-path dynamic sliding playback trigger mode

        Args:
            arguments: Dictionary containing:
                - mode (int): Trigger mode value
                             0 - Internal trigger
                             1 - External trigger
                             2 - GPS trigger
                             3 - NTP trigger
                             4 - Program control trigger

        Returns:
            List[TextContent]: Response containing status and result data
        """
        try:
            mode = arguments.get('mode')
            if mode is None:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Missing required parameter: mode',
                    'timestamp': time.time()
                }, indent=2))]

            # Validate mode value
            if not isinstance(mode, int) or mode < 0 or mode > 4:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Invalid mode value. Must be integer between 0-4',
                    'valid_modes': {
                        0: 'Internal trigger',
                        1: 'External trigger',
                        2: 'GPS trigger',
                        3: 'NTP trigger',
                        4: 'Program control trigger'
                    },
                    'timestamp': time.time()
                }, indent=2))]

            from tools.ch_emu_slide_trigger import send_fading_slide_trigger_mode

            logger.info(f"Setting fading slide trigger mode to: {mode}")
            status_code, result_data = await asyncio.to_thread(send_fading_slide_trigger_mode, mode)

            if status_code == 0:
                response_data = {
                    'status': 'success',
                    'message': f'Fading slide trigger mode set to {mode} successfully',
                    'mode': mode,
                    'status_code': status_code,
                    'result_data': result_data,
                    'network_status': 'Configured direct connection',
                    'timestamp': time.time()
                }
                logger.info(f"Fading slide trigger mode set successfully: mode={mode}")
            else:
                response_data = {
                    'status': 'error',
                    'message': f'Failed to set fading slide trigger mode',
                    'mode': mode,
                    'status_code': status_code,
                    'error_details': result_data,
                    'network_status': 'Direct connection failed',
                    'timestamp': time.time()
                }
                logger.error(f"Failed to set fading slide trigger mode: status_code={status_code}, error={result_data}")

            return [TextContent(type="text", text=json.dumps(response_data, indent=2))]

        except Exception as e:
            logger.error(f"Error in send_fading_slide_trigger_mode: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to send fading slide trigger mode: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_generate_lx10_config(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Generate LX10 configuration file with customizable parameters

        Args:
            arguments: Dictionary containing configuration parameters

        Returns:
            List[TextContent]: Response containing status and result data
        """
        try:
            # Import the generator function
            from tools.lx10cfg_generator import generate_lx10_config

            logger.info("Generating LX10 configuration file...")
            logger.debug(f"Arguments received: {arguments}")

            # Extract parameters with defaults
            task_count = arguments.get('task_count', 1)
            start_time_offset = arguments.get('start_time_offset', 60)
            duration_minutes = arguments.get('duration_minutes', 10)
            work_modes = arguments.get('work_modes', ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"])
            multi_task_work_modes = arguments.get('multi_task_work_modes', None)
            core_network_mode = arguments.get('core_network_mode', "GALAXYSPACE_CORE")
            gateway_longitude = arguments.get('gateway_longitude', 120.958698)
            gateway_latitude = arguments.get('gateway_latitude', 31.8877)
            gateway_altitude = arguments.get('gateway_altitude', 31.96)
            satellite_sideways_angle = arguments.get('satellite_sideways_angle', 180.1)
            dvb_antenna_in_use = arguments.get('dvb_antenna_in_use', 1)
            gaze_wave_positions = arguments.get('gaze_wave_positions', None)
            starlink_signal_strength_threshold = arguments.get('starlink_signal_strength_threshold', 0)
            starlink_signal_strength_threshold2 = arguments.get('starlink_signal_strength_threshold2', 100)
            ldpc_ip_test_mode = arguments.get('ldpc_ip_test_mode', 0)
            polar_algo_select = arguments.get('polar_algo_select', 0)
            nav_message_enable = arguments.get('nav_message_enable', True)

            # Ka bypass mode configuration parameters
            ka_bypass_tx_ch1_to_rx = arguments.get('ka_bypass_tx_ch1_to_rx', 2)
            ka_bypass_tx_ch2_to_rx = arguments.get('ka_bypass_tx_ch2_to_rx', 1)
            ka_bypass_tx_ch3_to_rx = arguments.get('ka_bypass_tx_ch3_to_rx', 1)
            ka_bypass_tx_ch4_to_rx = arguments.get('ka_bypass_tx_ch4_to_rx', 1)
            ka_bypass_ch1_mode = arguments.get('ka_bypass_ch1_mode', 1)
            ka_bypass_ch2_mode = arguments.get('ka_bypass_ch2_mode', 1)
            ka_bypass_ch3_mode = arguments.get('ka_bypass_ch3_mode', 0)
            ka_bypass_ch4_mode = arguments.get('ka_bypass_ch4_mode', 0)

            verbose = arguments.get('verbose', True)

            # Validate parameters
            if task_count < 1 or task_count > 30:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'task_count must be between 1 and 30',
                    'timestamp': time.time()
                }, indent=2))]

            if start_time_offset < 0:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'start_time_offset must be non-negative',
                    'timestamp': time.time()
                }, indent=2))]

            if duration_minutes < 1 or duration_minutes > 60:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'duration_minutes must be between 1 and 60',
                    'timestamp': time.time()
                }, indent=2))]

            if gateway_longitude < -180 or gateway_longitude > 180:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'gateway_longitude must be between -180 and 180',
                    'timestamp': time.time()
                }, indent=2))]

            if gateway_latitude < -90 or gateway_latitude > 90:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'gateway_latitude must be between -90 and 90',
                    'timestamp': time.time()
                }, indent=2))]

            # Validate work modes
            valid_work_modes = [
            "REGULAR_NTN_MODE",
            "CHANNEL_ALGORITHM_TEST_MODE",
            "STARLINK_SPECTRUM_MODE",
            "PENGCHENG_BASEBAND_TEST",
            "KA_PHASED_ARRAY_TEST",
            "TERMINAL_SIGNAL_BYPASS_MODE"
        ]

            for mode in work_modes:
                if mode not in valid_work_modes:
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': f'Invalid work mode: {mode}. Valid modes: {valid_work_modes}',
                        'timestamp': time.time()
                    }, indent=2))]

            # Validate per-task work modes if provided
            if multi_task_work_modes is not None:
                if not isinstance(multi_task_work_modes, list):
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': 'multi_task_work_modes must be an array of arrays of work mode names',
                        'timestamp': time.time()
                    }, indent=2))]
                for idx, mlist in enumerate(multi_task_work_modes):
                    if not isinstance(mlist, list):
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'multi_task_work_modes[{idx}] must be an array of work mode names',
                            'timestamp': time.time()
                        }, indent=2))]
                    for mode in mlist:
                        if mode not in valid_work_modes:
                            return [TextContent(type="text", text=json.dumps({
                                'status': 'error',
                                'message': f'Invalid work mode in multi_task_work_modes[{idx}]: {mode}. Valid modes: {valid_work_modes}',
                                'timestamp': time.time()
                            }, indent=2))]

            # Validate core network mode
            valid_core_modes = ["NO_CORE_NETWORK", "GALAXYSPACE_CORE", "PENGCHENG_CORE", "DUAL_CORE_NETWORK"]
            if core_network_mode not in valid_core_modes:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Invalid core network mode: {core_network_mode}. Valid modes: {valid_core_modes}',
                    'timestamp': time.time()
                }, indent=2))]

            # Validate gaze wave positions if provided
            if gaze_wave_positions is not None:
                if len(gaze_wave_positions) > 8:
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': 'Maximum 8 gaze wave positions are allowed',
                        'timestamp': time.time()
                    }, indent=2))]

                for i, pos in enumerate(gaze_wave_positions):
                    if not isinstance(pos, list) or len(pos) != 6:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} must be an array of 6 elements [beam_id, beam_type, enable, longitude, latitude, altitude]',
                            'timestamp': time.time()
                        }, indent=2))]

                    # Validate beam_id (should be integer >= 0)
                    if not isinstance(pos[0], (int, float)) or pos[0] < 0:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} beam_id must be a non-negative number',
                            'timestamp': time.time()
                        }, indent=2))]

                    # Validate beam_type (should be integer >= 0)
                    if not isinstance(pos[1], (int, float)) or pos[1] < 0:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} beam_type must be a non-negative number',
                            'timestamp': time.time()
                        }, indent=2))]

                    # Validate enable (should be boolean)
                    if not isinstance(pos[2], int) or pos[2] < 0:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} enable must be a non-negative integer (uint8)',
                            'timestamp': time.time()
                        }, indent=2))]

                    # Validate longitude
                    if pos[3] < -180 or pos[3] > 180:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} longitude must be between -180 and 180',
                            'timestamp': time.time()
                        }, indent=2))]

                    # Validate latitude
                    if pos[4] < -90 or pos[4] > 90:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} latitude must be between -90 and 90',
                            'timestamp': time.time()
                        }, indent=2))]

            # Validate channel algorithm params
            if ldpc_ip_test_mode not in [0, 1, 2]:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'ldpc_ip_test_mode must be 0, 1, or 2',
                    'timestamp': time.time()
                }, indent=2))]
            if polar_algo_select not in [0, 1, 2]:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'polar_algo_select must be 0, 1, or 2',
                    'timestamp': time.time()
                }, indent=2))]

            logger.info(f"Generating LX10 config with {task_count} tasks, work_modes: {work_modes}, multi_task_work_modes: {multi_task_work_modes}")

            # Call the generator function
            success = generate_lx10_config(
                task_count=task_count,
                start_time_offset=start_time_offset,
                duration_minutes=duration_minutes,
                work_modes=work_modes,
                core_network_mode=core_network_mode,
                gateway_longitude=gateway_longitude,
                gateway_latitude=gateway_latitude,
                gateway_altitude=gateway_altitude,
                satellite_sideways_angle=satellite_sideways_angle,
                dvb_antenna_in_use=dvb_antenna_in_use,
                gaze_wave_positions=gaze_wave_positions,
                starlink_signal_strength_threshold=starlink_signal_strength_threshold,
                starlink_signal_strength_threshold2=starlink_signal_strength_threshold2,
                ldpc_ip_test_mode=ldpc_ip_test_mode,
                polar_algo_select=polar_algo_select,
                nav_message_enable=nav_message_enable,
                ka_bypass_tx_ch1_to_rx=ka_bypass_tx_ch1_to_rx,
                ka_bypass_tx_ch2_to_rx=ka_bypass_tx_ch2_to_rx,
                ka_bypass_tx_ch3_to_rx=ka_bypass_tx_ch3_to_rx,
                ka_bypass_tx_ch4_to_rx=ka_bypass_tx_ch4_to_rx,
                ka_bypass_ch1_mode=ka_bypass_ch1_mode,
                ka_bypass_ch2_mode=ka_bypass_ch2_mode,
                ka_bypass_ch3_mode=ka_bypass_ch3_mode,
                ka_bypass_ch4_mode=ka_bypass_ch4_mode,
                verbose=verbose,
                multi_task_work_modes=multi_task_work_modes,
                output_path=str(board_access.local_config_file()) if runtime_settings.desktop() else None,
            )

            if success:
                # Fixed output path as defined in the generator
                output_path = str(board_access.local_config_file()) if runtime_settings.desktop() else board_access.DEFAULT_BOARD_CONFIG
                file_size = 0
                try:
                    import os
                    if os.path.exists(output_path):
                        file_size = os.path.getsize(output_path)
                    else:
                        fallback_path = "/tmp/lx10cfg.dat"
                        if os.path.exists(fallback_path):
                            output_path = fallback_path
                            file_size = os.path.getsize(fallback_path)
                except Exception as e:
                    logger.warning(f"Could not get file size: {e}")

                device_output_path = None
                if runtime_settings.desktop():
                    device_output_path = board_access.board_config_file()
                    await asyncio.to_thread(board_access.publish_config, output_path, device_output_path)

                response_data = {
                    'status': 'success',
                    'message': 'LX10配置文件生成成功',
                    'output_path': output_path,
                    **({'device_output_path': device_output_path} if device_output_path else {}),
                    'file_size': file_size,
                    'task_count': task_count,
                    'work_modes': work_modes,
                    'multi_task_work_modes': multi_task_work_modes,
                    'core_network_mode': core_network_mode,
                    'gateway_position': {
                        'longitude': gateway_longitude,
                        'latitude': gateway_latitude,
                        'altitude': gateway_altitude
                    },
                    'attitude_orbit_control': {
                        'satellite_sideways_angle': satellite_sideways_angle,
                        'dvb_antenna_in_use': dvb_antenna_in_use
                    },
                    'channel_algorithms': {
                        'ldpc_ip_test_mode': ldpc_ip_test_mode,
                        'polar_algo_select': polar_algo_select
                    },
                    'starlink_thresholds': {
                        'threshold1': starlink_signal_strength_threshold,
                        'threshold2': starlink_signal_strength_threshold2
                    },
                    'nav_message_enabled': nav_message_enable,
                    'timestamp': time.time()
                }

                logger.info(f"LX10 configuration file generated successfully: {output_path} ({file_size} bytes)")
            else:
                response_data = {
                    'status': 'error',
                    'message': 'LX10配置文件生成失败',
                    'timestamp': time.time()
                }

                logger.error("LX10 configuration file generation failed")

            return [TextContent(type="text", text=json.dumps(response_data, indent=2))]

        except ImportError as e:
            logger.error(f"Failed to import lx10cfg_generator: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to import LX10 config generator module: {str(e)}',
                'error_type': 'import_error',
                'suggestions': [
                    'Ensure lx10cfg_generator.py is in the tools directory',
                    'Check that the tools directory is in the Python path',
                    'Verify all dependencies are available'
                ],
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            logger.error(f"Error in generate_lx10_config: {e}")
            import traceback
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to generate LX10 configuration: {str(e)}',
                'error_type': 'execution_error',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_generate_lx10_config_custom_start(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Generate LX10 configuration file with custom start time in UTC format

        Args:
            arguments: Dictionary containing configuration parameters with UTC start time

        Returns:
            List[TextContent]: Response containing status and result data
        """
        try:
            # Import the generator functions
            from tools.lx10cfg_generator_custom_start import (
                generate_lx10_config_custom_start,
                validate_utc_time_format
            )

            logger.info("Generating LX10 configuration file with custom UTC start time...")
            logger.debug(f"Arguments received: {arguments}")

            # Extract and validate start_time_utc (required parameter)
            start_time_utc = arguments.get('start_time_utc')
            if not start_time_utc:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'start_time_utc parameter is required',
                    'expected_format': 'YYYY-MM-DD HH:MM:SS or YYYY-MM-DD',
                    'example': '2025-05-15 12:30:00',
                    'timestamp': time.time()
                }, indent=2))]

            # Validate time format
            validation_result = validate_utc_time_format(start_time_utc)
            if not validation_result['valid']:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Invalid UTC time format',
                    'error_details': validation_result['error_message'],
                    'input_value': start_time_utc,
                    'validation_checks': validation_result['checks'],
                    'expected_format': 'YYYY-MM-DD HH:MM:SS or YYYY-MM-DD',
                    'examples': [
                        '2025-05-15 12:30:00',
                        '2025-05-15'
                    ],
                    'timestamp': time.time()
                }, indent=2))]

            logger.info(f"UTC time validated successfully: {start_time_utc} -> {validation_result['beidou_seconds']} BeiDou seconds")

            # Extract other parameters with defaults
            duration_minutes = arguments.get('duration_minutes', 10)
            work_modes = arguments.get('work_modes', ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"])
            core_network_mode = arguments.get('core_network_mode', "GALAXYSPACE_CORE")
            gateway_longitude = arguments.get('gateway_longitude', 120.958698)
            gateway_latitude = arguments.get('gateway_latitude', 31.8877)
            gateway_altitude = arguments.get('gateway_altitude', 31.96)
            satellite_sideways_angle = arguments.get('satellite_sideways_angle', 180.1)
            dvb_antenna_in_use = arguments.get('dvb_antenna_in_use', 1)
            gaze_wave_positions = arguments.get('gaze_wave_positions', None)
            starlink_signal_strength_threshold = arguments.get('starlink_signal_strength_threshold', 0)
            starlink_signal_strength_threshold2 = arguments.get('starlink_signal_strength_threshold2', 100)
            ldpc_ip_test_mode = arguments.get('ldpc_ip_test_mode', 0)
            polar_algo_select = arguments.get('polar_algo_select', 0)
            nav_message_enable = arguments.get('nav_message_enable', True)
            verbose = arguments.get('verbose', True)

            # Validate parameters
            if duration_minutes < 1 or duration_minutes > 1440:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'duration_minutes must be between 1 and 1440 (24 hours)',
                    'timestamp': time.time()
                }, indent=2))]

            if gateway_longitude < -180 or gateway_longitude > 180:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'gateway_longitude must be between -180 and 180',
                    'timestamp': time.time()
                }, indent=2))]

            if gateway_latitude < -90 or gateway_latitude > 90:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'gateway_latitude must be between -90 and 90',
                    'timestamp': time.time()
                }, indent=2))]

            # Validate work modes
            valid_work_modes = [
                "REGULAR_NTN_MODE",
                "CHANNEL_ALGORITHM_TEST_MODE",
                "STARLINK_SPECTRUM_MODE",
                "PENGCHENG_BASEBAND_TEST",
                "KA_PHASED_ARRAY_TEST",
                "TERMINAL_SIGNAL_BYPASS_MODE"
            ]

            for mode in work_modes:
                if mode not in valid_work_modes:
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': f'Invalid work mode: {mode}. Valid modes: {valid_work_modes}',
                        'timestamp': time.time()
                    }, indent=2))]

            # Validate core network mode
            valid_core_modes = ["NO_CORE_NETWORK", "GALAXYSPACE_CORE", "PENGCHENG_CORE", "DUAL_CORE_NETWORK"]
            if core_network_mode not in valid_core_modes:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': f'Invalid core network mode: {core_network_mode}. Valid modes: {valid_core_modes}',
                    'timestamp': time.time()
                }, indent=2))]

            # Validate gaze wave positions if provided
            if gaze_wave_positions is not None:
                if len(gaze_wave_positions) > 8:
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': 'Maximum 8 gaze wave positions are allowed',
                        'timestamp': time.time()
                    }, indent=2))]

                for i, pos in enumerate(gaze_wave_positions):
                    if not isinstance(pos, list) or len(pos) != 6:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} must be an array of 6 elements [beam_id, beam_type, enable, longitude, latitude, altitude]',
                            'timestamp': time.time()
                        }, indent=2))]

                    # Validate longitude and latitude
                    if pos[3] < -180 or pos[3] > 180:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} longitude must be between -180 and 180',
                            'timestamp': time.time()
                        }, indent=2))]

                    if pos[4] < -90 or pos[4] > 90:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'Gaze wave position {i} latitude must be between -90 and 90',
                            'timestamp': time.time()
                        }, indent=2))]

            # Validate channel algorithm params
            if ldpc_ip_test_mode not in [0, 1, 2]:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'ldpc_ip_test_mode must be 0, 1, or 2',
                    'timestamp': time.time()
                }, indent=2))]

            if polar_algo_select not in [0, 1, 2]:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'polar_algo_select must be 0, 1, or 2',
                    'timestamp': time.time()
                }, indent=2))]

            logger.info(f"Generating LX10 config with UTC start time: {start_time_utc}, work_modes: {work_modes}")

            # Call the generator function
            output_path = generate_lx10_config_custom_start(
                output_path=str(board_access.local_config_file()) if runtime_settings.desktop() else board_access.DEFAULT_BOARD_CONFIG,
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
                verbose=verbose
            )

            device_output_path = None
            if runtime_settings.desktop():
                device_output_path = board_access.board_config_file()
                await asyncio.to_thread(board_access.publish_config, output_path, device_output_path)

            # Get file size
            file_size = 0
            try:
                import os
                if os.path.exists(output_path):
                    file_size = os.path.getsize(output_path)
            except Exception as e:
                logger.warning(f"Could not get file size: {e}")

            # Calculate end time for response
            end_time_beidou_seconds = validation_result['beidou_seconds'] + int(duration_minutes * 60)

            response_data = {
                'status': 'success',
                'message': 'LX10 configuration file generated successfully with custom UTC start time',
                'output_path': output_path,
                **({'device_output_path': device_output_path} if device_output_path else {}),
                'file_size': file_size,
                'start_time_utc': start_time_utc,
                'start_time_beidou_seconds': validation_result['beidou_seconds'],
                'end_time_beidou_seconds': end_time_beidou_seconds,
                'duration_minutes': duration_minutes,
                'work_modes': work_modes,
                'core_network_mode': core_network_mode,
                'gateway_position': {
                    'longitude': gateway_longitude,
                    'latitude': gateway_latitude,
                    'altitude': gateway_altitude
                },
                'attitude_orbit_control': {
                    'satellite_sideways_angle': satellite_sideways_angle,
                    'dvb_antenna_in_use': dvb_antenna_in_use
                },
                'channel_algorithms': {
                    'ldpc_ip_test_mode': ldpc_ip_test_mode,
                    'polar_algo_select': polar_algo_select
                },
                'starlink_thresholds': {
                    'threshold1': starlink_signal_strength_threshold,
                    'threshold2': starlink_signal_strength_threshold2
                },
                'nav_message_enabled': nav_message_enable,
                'time_validation': {
                    'format_type': validation_result['format_type'],
                    'parsed_datetime': str(validation_result['parsed_datetime']),
                    'all_checks_passed': validation_result['valid']
                },
                'timestamp': time.time()
            }

            logger.info(f"LX10 configuration file generated successfully: {output_path} ({file_size} bytes)")
            return [TextContent(type="text", text=json.dumps(response_data, indent=2))]

        except ImportError as e:
            logger.error(f"Failed to import lx10cfg_generator_custom_start: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to import LX10 config generator module: {str(e)}',
                'error_type': 'import_error',
                'suggestions': [
                    'Ensure lx10cfg_generator_custom_start.py is in the tools directory',
                    'Check that the tools directory is in the Python path',
                    'Verify all dependencies are available'
                ],
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            logger.error(f"Error in generate_lx10_config_custom_start: {e}")
            import traceback
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to generate LX10 configuration: {str(e)}',
                'error_type': 'execution_error',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_generate_lx10_config_custom_multi(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Generate multi-task LX10 configuration (up to 30 tasks) using JSON-style plan.
        """
        try:
            from tools.lx10cfg_generator_custom_multi import generate_lx10_config_custom_multi
            from tools.lx10cfg_generator_custom_start import validate_utc_time_format

            logger.info("Generating LX10 configuration file (multi-task)")
            logger.debug(f"Arguments received: {arguments}")

            tasks = arguments.get('tasks')
            if not tasks or not isinstance(tasks, list):
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'tasks 参数必须是非空数组',
                    'example': {'tasks': [{'task_name': 'T1', 'duration_minutes': 10}]},
                    'timestamp': time.time()
                }, indent=2))]
            if len(tasks) > 30:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': '最多支持30个任务',
                    'timestamp': time.time()
                }, indent=2))]

            defaults = arguments.get('defaults', {})
            base_start_utc = arguments.get('base_start_utc')
            auto_chain = arguments.get('auto_chain', True)
            chain_gap_minutes = arguments.get('chain_gap_minutes', 0)
            requested_path = arguments.get('output_path', board_access.board_config_file())
            output_path = str(board_access.local_config_file()) if runtime_settings.desktop() else requested_path
            verbose = arguments.get('verbose', True)

            valid_work_modes = [
                "REGULAR_NTN_MODE",
                "CHANNEL_ALGORITHM_TEST_MODE",
                "STARLINK_SPECTRUM_MODE",
                "PENGCHENG_BASEBAND_TEST",
                "KA_PHASED_ARRAY_TEST",
                "TERMINAL_SIGNAL_BYPASS_MODE",
            ]
            valid_core_modes = ["NO_CORE_NETWORK", "GALAXYSPACE_CORE", "PENGCHENG_CORE", "DUAL_CORE_NETWORK"]

            def _check_time(label: str, value: str):
                res = validate_utc_time_format(value)
                if not res['valid']:
                    raise ValueError(f"{label} 格式非法: {res['error_message']}")

            # Validate base start time if provided
            if base_start_utc:
                _check_time("base_start_utc", base_start_utc)

            # Validate defaults work_modes if present
            if isinstance(defaults, dict) and 'work_modes' in defaults:
                for mode in defaults.get('work_modes', []):
                    if mode not in valid_work_modes:
                        return [TextContent(type="text", text=json.dumps({
                            'status': 'error',
                            'message': f'defaults.work_modes 包含非法模式: {mode}',
                            'valid_modes': valid_work_modes,
                            'timestamp': time.time()
                        }, indent=2))]

            # Per-task validation
            for idx, task in enumerate(tasks):
                if not isinstance(task, dict):
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': f'任务 {idx+1} 不是对象',
                        'timestamp': time.time()
                    }, indent=2))]
                if 'duration_minutes' in task and (task['duration_minutes'] is None or task['duration_minutes'] <= 0):
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': f'任务 {idx+1} 的 duration_minutes 必须大于0',
                        'timestamp': time.time()
                    }, indent=2))]
                if 'start_time_utc' in task and task.get('start_time_utc'):
                    _check_time(f"tasks[{idx}].start_time_utc", task['start_time_utc'])
                if 'end_time_utc' in task and task.get('end_time_utc'):
                    _check_time(f"tasks[{idx}].end_time_utc", task['end_time_utc'])
                if 'work_modes' in task:
                    for mode in task.get('work_modes', []):
                        if mode not in valid_work_modes:
                            return [TextContent(type="text", text=json.dumps({
                                'status': 'error',
                                'message': f'任务 {idx+1} 的工作模式非法: {mode}',
                                'valid_modes': valid_work_modes,
                                'timestamp': time.time()
                            }, indent=2))]
                if 'core_network_mode' in task and task.get('core_network_mode') not in valid_core_modes:
                    return [TextContent(type="text", text=json.dumps({
                        'status': 'error',
                        'message': f"任务 {idx+1} 的核心网模式非法: {task.get('core_network_mode')}",
                        'valid_core_modes': valid_core_modes,
                        'timestamp': time.time()
                    }, indent=2))]

            output_path = generate_lx10_config_custom_multi(
                output_path=output_path,
                tasks=tasks,
                defaults=defaults,
                base_start_utc=base_start_utc,
                auto_chain=auto_chain,
                chain_gap_minutes=chain_gap_minutes,
                verbose=verbose,
            )

            if runtime_settings.desktop():
                await asyncio.to_thread(board_access.publish_config, output_path, requested_path)

            file_size = 0
            try:
                if os.path.exists(output_path):
                    file_size = os.path.getsize(output_path)
            except Exception as e:
                logger.warning(f"Could not get file size for multi-task config: {e}")

            response_data = {
                'status': 'success',
                'message': 'LX10多任务配置文件生成成功',
                'output_path': output_path,
                **({'device_output_path': requested_path} if runtime_settings.desktop() else {}),
                'file_size': file_size,
                'task_count': len(tasks),
                'auto_chain': auto_chain,
                'chain_gap_minutes': chain_gap_minutes,
                'base_start_utc': base_start_utc,
                'timestamp': time.time()
            }
            return [TextContent(type="text", text=json.dumps(response_data, indent=2))]

        except ImportError as e:
            logger.error(f"Failed to import lx10cfg_generator_custom_multi: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to import LX10 multi-task generator module: {str(e)}',
                'error_type': 'import_error',
                'suggestions': [
                    'Ensure lx10cfg_generator_custom_multi.py is in the tools directory',
                    'Check that the tools directory is in the Python path',
                    'Verify all dependencies are available'
                ],
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            logger.error(f"Error in generate_lx10_config_custom_multi: {e}")
            import traceback
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to generate LX10 multi-task configuration: {str(e)}',
                'error_type': 'execution_error',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_verify_lx10_config(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Verify and parse LX10 configuration file

        Args:
            arguments: Dictionary containing:
                - file_path (str): Path to the LX10 configuration file

        Returns:
            List[TextContent]: Response containing parsed configuration information
        """
        try:
            # Import the verification function
            from tools.lx10cfg_verify import get_lx10_config_info

            # Extract parameters with default
            file_path = arguments.get('file_path', board_access.board_config_file())

            logger.info(f"Verifying LX10 configuration file: {file_path}")

            # Call the verification function
            if runtime_settings.desktop() and file_path != str(board_access.local_config_file()):
                import tempfile

                def verify_board_file():
                    with tempfile.TemporaryDirectory() as directory, board_access.board_sftp() as sftp:
                        local_file = os.path.join(directory, "lx10cfg.dat")
                        sftp.get(file_path, local_file)
                        return get_lx10_config_info(local_file)

                config_info = await asyncio.to_thread(verify_board_file)
            else:
                config_info = get_lx10_config_info(file_path)

            # Check if the result indicates an error
            if config_info.startswith("错误:") or config_info.startswith("解析配置文件时出错:"):
                response_data = {
                    'status': 'error',
                    'message': 'LX10配置文件解析失败',
                    'file_path': file_path,
                    'error_details': config_info,
                    'timestamp': time.time()
                }
                logger.error(f"LX10 config verification failed: {config_info}")
            else:
                response_data = {
                    'status': 'success',
                    'message': 'LX10配置文件解析成功',
                    'file_path': file_path,
                    'config_content': config_info,
                    'timestamp': time.time()
                }
                logger.info(f"LX10 config verification completed successfully for: {file_path}")

            return [TextContent(type="text", text=json.dumps(response_data, indent=2, ensure_ascii=False))]

        except ImportError as e:
            logger.error(f"Failed to import lx10cfg_verify: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to import LX10 config verification module: {str(e)}',
                'error_type': 'import_error',
                'suggestions': [
                    'Ensure lx10cfg_verify.py is in the tools directory',
                    'Check that the tools directory is in the Python path',
                    'Verify all dependencies are available'
                ],
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]
        except Exception as e:
            logger.error(f"Error in verify_lx10_config: {e}")
            import traceback
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to verify LX10 configuration: {str(e)}',
                'error_type': 'execution_error',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    async def _tool_get_log_components_info(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Get information about available hardware and software components for log collection

        Args:
            arguments: Dictionary (no parameters required)

        Returns:
            List[TextContent]: Response containing components information
        """
        try:
            logger.info("Getting log components information")

            # Call the function to get available components
            components_info = log_collector.get_available_components()

            response_data = {
                'status': 'success',
                'message': '日志组件信息获取成功',
                'components_info': components_info,
                'timestamp': time.time()
            }

            logger.info("Log components information retrieved successfully")

            return [TextContent(type="text", text=json.dumps(response_data, indent=2, ensure_ascii=False))]

        except Exception as e:
            logger.error(f"Error in get_log_components_info: {e}")
            import traceback
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to get log components info: {str(e)}',
                'error_type': 'execution_error',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    async def _tool_get_version_info(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Read and return system version information from a version file"""
        try:
            version_file_path = arguments.get('version_file_path', '/opt/running_versions')
            info = await asyncio.to_thread(version_info.get_version_info, version_file_path)
            return [TextContent(type="text", text=json.dumps({
                'status': 'success' if info.get('status') in ['available', 'unavailable'] else 'error',
                'message': '版本信息读取成功' if info.get('status') != 'error' else '版本信息读取失败',
                'data': info,
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]
        except Exception as e:
            import traceback
            logger.error(f"Error in get_version_info: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to read version info: {str(e)}',
                'error_type': 'execution_error',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    async def _tool_role_process_admin(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Manage fixed process groups on logical servers through SSH"""
        server_id = arguments.get('server_id')
        action = arguments.get('action')
        if not server_id or not action:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': 'Missing required parameters: server_id and action are mandatory',
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

        try:
            result = self.role_process_admin.execute(server_id, action)
            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': f'Action {action} executed on {server_id}',
                'data': result,
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]
        except Exception as e:
            import traceback
            logger.error(f"Error in role_process_admin: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to execute role process admin action: {str(e)}',
                'server_id': server_id,
                'action': action,
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    async def _tool_collect_logs_by_hardware_async(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Asynchronously collect logs by hardware board

        Args:
            arguments: Dictionary containing:
                - hardware_list (List[str]): List of hardware board names
                - current_time (str): Current time string (format: 'YYYY-MM-DD HH:MM:SS')
                - issue_description (str): Issue description
                - environment_info (str): Environment information
                - service_name (str): Service name
                - sftp_username (str, optional): SFTP username from the workstation profile by default
                - sftp_password (str, optional): SFTP password from the workstation profile by default
                - output_dir (str, optional): Output directory for archive

        Returns:
            List[TextContent]: Response containing task creation results
        """
        try:
            # Extract parameters
            hardware_list = arguments.get('hardware_list', [])
            current_time = arguments.get('current_time')
            issue_description = arguments.get('issue_description')
            environment_info = arguments.get('environment_info')
            service_name = arguments.get('service_name')
            sftp_username = arguments.get('sftp_username')
            sftp_password = arguments.get('sftp_password')
            output_dir = log_output_directory(arguments)
            project_code = arguments.get('project_code', 'oam_lx10')

            # Validate required parameters
            if not hardware_list:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'hardware_list is required and cannot be empty',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not current_time:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'current_time is required (format: YYYY-MM-DD HH:MM:SS)',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not issue_description:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'issue_description is required',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not environment_info:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'environment_info is required',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not service_name:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'service_name is required',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            logger.info(f"Starting asynchronous hardware log collection for: {hardware_list}")

            # Call the asynchronous log collection function
            result = log_collector.collect_logs_by_hardware_async(
                hardware_list=hardware_list,
                current_time=current_time,
                issue_description=issue_description,
                environment_info=environment_info,
                service_name=service_name,
                sftp_username=sftp_username,
                sftp_password=sftp_password,
                output_dir=output_dir,
                project_code=project_code
            )

            if result.get('success'):
                logger.info(f"Asynchronous hardware log collection task created: {result.get('task_id')}")
            else:
                logger.warning(f"Asynchronous hardware log collection task rejected: {result.get('message')}")

            result.setdefault("timestamp", time.time())
            return [TextContent(type="text", text=json.dumps(result, indent=2, ensure_ascii=False))]

        except Exception as e:
            logger.error(f"Error creating asynchronous hardware log collection task: {str(e)}")
            error_response = {
                'status': 'error',
                'message': f'创建异步硬件日志收集任务失败: {str(e)}',
                'task_id': None,
                'timestamp': time.time()
            }
            return [TextContent(type="text", text=json.dumps(error_response, indent=2, ensure_ascii=False))]

    async def _tool_collect_logs_by_software_async(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Asynchronously collect logs by software component

        Args:
            arguments: Dictionary containing:
                - software_list (List[str]): List of software component names
                - current_time (str): Current time string (format: 'YYYY-MM-DD HH:MM:SS')
                - issue_description (str): Issue description
                - environment_info (str): Environment information
                - service_name (str): Service name
                - sftp_username (str, optional): SFTP username from the workstation profile by default
                - sftp_password (str, optional): SFTP password from the workstation profile by default
                - output_dir (str, optional): Output directory for archive

        Returns:
            List[TextContent]: Response containing task creation results
        """
        try:
            # Extract parameters
            software_list = arguments.get('software_list', [])
            current_time = arguments.get('current_time')
            issue_description = arguments.get('issue_description')
            environment_info = arguments.get('environment_info')
            service_name = arguments.get('service_name')
            sftp_username = arguments.get('sftp_username')
            sftp_password = arguments.get('sftp_password')
            output_dir = log_output_directory(arguments)
            project_code = arguments.get('project_code', 'oam_lx10')

            # Validate required parameters
            if not software_list:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'software_list is required and cannot be empty',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not current_time:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'current_time is required (format: YYYY-MM-DD HH:MM:SS)',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not issue_description:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'issue_description is required',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not environment_info:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'environment_info is required',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            if not service_name:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'service_name is required',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            logger.info(f"Starting asynchronous software log collection for: {software_list}")

            # Call the asynchronous log collection function
            result = log_collector.collect_logs_by_software_async(
                software_list=software_list,
                current_time=current_time,
                issue_description=issue_description,
                environment_info=environment_info,
                service_name=service_name,
                sftp_username=sftp_username,
                sftp_password=sftp_password,
                output_dir=output_dir,
                project_code=project_code
            )

            if result.get('success'):
                logger.info(f"Asynchronous software log collection task created: {result.get('task_id')}")
            else:
                logger.warning(f"Asynchronous software log collection task rejected: {result.get('message')}")

            result.setdefault("timestamp", time.time())
            return [TextContent(type="text", text=json.dumps(result, indent=2, ensure_ascii=False))]

        except Exception as e:
            logger.error(f"Error creating asynchronous software log collection task: {str(e)}")
            error_response = {
                'status': 'error',
                'message': f'创建异步软件日志收集任务失败: {str(e)}',
                'task_id': None,
                'timestamp': time.time()
            }
            return [TextContent(type="text", text=json.dumps(error_response, indent=2, ensure_ascii=False))]

    async def _tool_collect_all_logs_async(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """
        Asynchronously collect all available logs in the system

        Args:
            arguments: Dictionary containing:
                - current_time (str): Current time string (format: 'YYYY-MM-DD HH:MM:SS')
                - sftp_username (str, optional): SFTP username from the workstation profile by default
                - sftp_password (str, optional): SFTP password from the workstation profile by default
                - output_dir (str, optional): Output directory for archive

        Returns:
            List[TextContent]: Response containing task creation results
        """
        try:
            # Extract parameters
            current_time = arguments.get('current_time')
            sftp_username = arguments.get('sftp_username')
            sftp_password = arguments.get('sftp_password')
            output_dir = log_output_directory(arguments)
            project_code = arguments.get('project_code', 'oam_lx10')

            # Validate required parameters
            if not current_time:
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'current_time is required (format: YYYY-MM-DD HH:MM:SS)',
                    'task_id': None,
                    'timestamp': time.time()
                }, indent=2, ensure_ascii=False))]

            logger.info("Starting asynchronous collection of all logs")

            # Call the asynchronous log collection function
            result = log_collector.collect_all_logs_async(
                current_time=current_time,
                issue_description=arguments.get("issue_description", ""),
                environment_info=arguments.get("environment_info", ""),
                service_name=arguments.get("service_name", "Raven"),
                sftp_username=sftp_username,
                sftp_password=sftp_password,
                output_dir=output_dir,
                project_code=project_code
            )

            if result.get('success'):
                logger.info(f"Asynchronous all logs collection task created: {result.get('task_id')}")
            else:
                logger.warning(f"Asynchronous all logs collection task rejected: {result.get('message')}")

            result.setdefault("timestamp", time.time())
            return [TextContent(type="text", text=json.dumps(result, indent=2, ensure_ascii=False))]

        except Exception as e:
            logger.error(f"Error creating asynchronous all logs collection task: {str(e)}")
            error_response = {
                'status': 'error',
                'message': f'创建异步全量日志收集任务失败: {str(e)}',
                'task_id': None,
                'timestamp': time.time()
            }
            return [TextContent(type="text", text=json.dumps(error_response, indent=2, ensure_ascii=False))]

    async def _tool_get_simulation_defaults(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Query auto_start_tasks configuration from config/mcp_config.json"""
        try:
            import os
            import json
            config_path = runtime_settings.data_path('config', 'mcp_config.json')
            if not os.path.exists(config_path):
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Configuration file not found',
                    'config_path': str(config_path),
                    'timestamp': time.time()
                }, indent=2))]
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)

            auto_start_tasks = config.get('auto_start_tasks', {})

            # Filter enabled tasks and remove 'enabled' field
            filtered_tasks = {}
            for task_name, task_config in auto_start_tasks.items():
                if task_config.get('enabled', False):
                    # Create a copy without the 'enabled' field
                    task_copy = {k: v for k, v in task_config.items() if k != 'enabled'}
                    filtered_tasks[task_name] = task_copy

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'data': {
                    'auto_start_tasks': filtered_tasks
                },
                'timestamp': time.time()
            }, indent=2))]
        except Exception as e:
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to read auto_start_tasks: {str(e)}',
                'timestamp': time.time()
            }, indent=2))]

    async def _tool_update_simulation_defaults(self, arguments: Dict[str, Any]) -> List[TextContent]:
        """Update auto_start_tasks configuration in config/mcp_config.json (deep-merge updates)"""
        try:
            import os
            import json

            updates_tasks = arguments.get('auto_start_tasks')  # dict or None
            create_missing_tasks = arguments.get('create_missing_tasks', True)

            if not isinstance(updates_tasks, dict) or any(
                not isinstance(update, dict) or not isinstance(update.get("parameters", {}), dict)
                for update in updates_tasks.values()
            ):
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Specify auto_start_tasks with a configuration object per task and object parameters',
                    'timestamp': time.time()
                }, indent=2))]

            config_path = runtime_settings.data_path('config', 'mcp_config.json')
            if not os.path.exists(config_path):
                return [TextContent(type="text", text=json.dumps({
                    'status': 'error',
                    'message': 'Configuration file not found',
                    'config_path': str(config_path),
                    'timestamp': time.time()
                }, indent=2))]

            # Read current config
            with open(config_path, 'r', encoding='utf-8') as f:
                config = json.load(f)

            def deep_merge(dst: dict, src: dict) -> dict:
                for k, v in src.items():
                    if isinstance(v, dict) and isinstance(dst.get(k), dict):
                        deep_merge(dst[k], v)
                    else:
                        dst[k] = v
                return dst

            # Apply updates to auto_start_tasks
            current_tasks = config.get('auto_start_tasks', {})
            for task_id, task_updates in updates_tasks.items():
                if task_id not in current_tasks:
                    if create_missing_tasks:
                        current_tasks[task_id] = {}
                    else:
                        continue
                current_tasks[task_id] = deep_merge(current_tasks.get(task_id, {}), task_updates)
            config['auto_start_tasks'] = current_tasks

            # Write back atomically
            tmp_path = config_path.with_suffix('.json.tmp')
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, config_path)
            self.task_controller.refresh_defaults({key: current_tasks[key] for key in updates_tasks if key in current_tasks})

            return [TextContent(type="text", text=json.dumps({
                'status': 'success',
                'message': 'Auto-start tasks configuration updated successfully',
                'updated_tasks': list(updates_tasks.keys()),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]
        except Exception as e:
            import traceback
            logger.error(f"Failed to update auto_start_tasks: {e}")
            return [TextContent(type="text", text=json.dumps({
                'status': 'error',
                'message': f'Failed to update auto_start_tasks: {str(e)}',
                'traceback': traceback.format_exc(),
                'timestamp': time.time()
            }, indent=2, ensure_ascii=False))]

    def _create_mcp_tools_interface(self):
        """Create an interface for calling MCP tools from sandbox code"""

        class MCPToolsInterface:
            """Interface class that supports attribute access for MCP tools"""

            def __init__(self, server_instance):
                self.server = server_instance
                self._available_tools = [
                    'send_satellite_ephemeris',
                    'send_satellite_quaternion',
                    'send_gnss_navigation_parameters',
                    'request_file_recollection',
                    'set_file_priority',
                    'start_satellite_upgrade',
                    'query_upgrade_status',
                    'send_tod_broadcast',
                    # 'batch_satellite_operations',
                    'satellite_health_check',
                    # 'create_background_task',
                    'start_background_task',
                    'stop_background_task',
                    # 'remove_background_task',
                    'list_background_tasks',
                    'get_task_status',
                    'stop_all_background_tasks',
                    'get_ftp_server_status',
                    'list_ftp_files',
                    # 'start_ftp_server',
                    # 'stop_ftp_server',
                    # 'send_ftp_request_custom',
                    'send_firmware_download_request',
                    # 'send_lingxi_test_config_request',
                    # 'send_lingxi_remote_data_request',
                    # 'send_lingxi_history_telemetry_request',
                    'trigger_plm_send_file_test',
                    'trigger_plm_forward_file_test',
                    'query_ftp_transfer_result',
                    'generate_lx10_config',
                    'verify_lx10_config',
                    'collect_logs_by_hardware_async',
                    'collect_logs_by_software_async',
                    'collect_all_logs_async',
                    'get_log_components_info',
                    'get_version_info',
                    'get_simulation_defaults',
                    'update_simulation_defaults',
                    'schedule_background_task',
                    'cancel_scheduled_task',
                    'list_scheduled_tasks',
                    # 'load_scheduled_tasks_from_config',
                    'execute_python_code',
                    'send_fading_slide_trigger_mode',
                    'generate_lx10_config_custom_start',
                    'generate_lx10_config_custom_multi'
                ]

                self._tool_map = {
                    'send_satellite_ephemeris': self.server._tool_send_satellite_ephemeris,
                    'send_satellite_quaternion': self.server._tool_send_satellite_quaternion,
                    'send_gnss_navigation_parameters': self.server._tool_send_gnss_navigation_parameters,
                    'request_file_recollection': self.server._tool_request_file_recollection,
                    'set_file_priority': self.server._tool_set_file_priority,
                    'start_satellite_upgrade': self.server._tool_start_satellite_upgrade,
                    'query_upgrade_status': self.server._tool_query_upgrade_status,
                    'send_tod_broadcast': self.server._tool_send_tod_broadcast,
                    # 'batch_satellite_operations': self.server._tool_batch_satellite_operations,
                    'satellite_health_check': self.server._tool_satellite_health_check,
                    # 'create_background_task': self.server._tool_create_background_task,
                    'start_background_task': self.server._tool_start_background_task,
                    'stop_background_task': self.server._tool_stop_background_task,
                    # 'remove_background_task': self.server._tool_remove_background_task,
                    'list_background_tasks': self.server._tool_list_background_tasks,
                    'get_task_status': self.server._tool_get_task_status,
                    'stop_all_background_tasks': self.server._tool_stop_all_background_tasks,
                    'schedule_background_task': self.server._tool_schedule_background_task,
                    'cancel_scheduled_task': self.server._tool_cancel_scheduled_task,
                    'list_scheduled_tasks': self.server._tool_list_scheduled_tasks,
                    # 'load_scheduled_tasks_from_config': self.server._tool_load_scheduled_tasks_from_config,
                    'get_ftp_server_status': self.server._tool_get_ftp_server_status,
                    'list_ftp_files': self.server._tool_list_ftp_files,
                    # 'start_ftp_server': self.server._tool_start_ftp_server,
                    # 'stop_ftp_server': self.server._tool_stop_ftp_server,
                    # 'send_ftp_request_custom': self.server._tool_send_ftp_request_custom,
                    'send_firmware_download_request': self.server._tool_send_firmware_download_request,
                    # 'send_lingxi_test_config_request': self.server._tool_send_lingxi_test_config_request,
                    # 'send_lingxi_remote_data_request': self.server._tool_send_lingxi_remote_data_request,
                    # 'send_lingxi_history_telemetry_request': self.server._tool_send_lingxi_history_telemetry_request,
                    'trigger_plm_send_file_test': self.server._tool_trigger_plm_send_file_test,
                    'trigger_plm_forward_file_test': self.server._tool_trigger_plm_forward_file_test,
                    'query_ftp_transfer_result': self.server._tool_query_ftp_transfer_result,
                    'execute_python_code': self.server._tool_execute_python_code,
                    'send_fading_slide_trigger_mode': self.server._tool_send_fading_slide_trigger_mode,
                    'generate_lx10_config': self.server._tool_generate_lx10_config,
                    'generate_lx10_config_custom_start': self.server._tool_generate_lx10_config_custom_start,
                    'generate_lx10_config_custom_multi': self.server._tool_generate_lx10_config_custom_multi,
                    'verify_lx10_config': self.server._tool_verify_lx10_config,
                    'collect_logs_by_hardware_async': self.server._tool_collect_logs_by_hardware_async,
                    'collect_logs_by_software_async': self.server._tool_collect_logs_by_software_async,
                    'collect_all_logs_async': self.server._tool_collect_all_logs_async,
                    'get_log_components_info': self.server._tool_get_log_components_info,
                    'get_version_info': self.server._tool_get_version_info,
                    'get_simulation_defaults': self.server._tool_get_simulation_defaults,
                    'update_simulation_defaults': self.server._tool_update_simulation_defaults,
                }

                self.help = """MCP Tools Interface:
- mcp_tools.call(tool_name, **kwargs): Call a tool synchronously
- mcp_tools.call_async(tool_name, **kwargs): Call a tool asynchronously
- mcp_tools.available_tools: List of available tool names
- mcp_tools.parse_result(result): Parse tool result from TextContent format

Example:
result = mcp_tools.call('get_ftp_server_status', random_string='')
parsed = mcp_tools.parse_result(result)
print(parsed['status'])"""

            @property
            def available_tools(self):
                """Get list of available tool names"""
                return self._available_tools.copy()

            async def call_async(self, tool_name: str, **kwargs):
                """Async wrapper for tool calls"""
                try:
                    logger.info(f"Sandbox calling tool: {tool_name}")
                    result = await self.server._execute_tool(tool_name, kwargs)
                    return result
                except Exception as e:
                    logger.error(f"Error calling tool {tool_name}: {e}")
                    return [{'type': 'text', 'text': json.dumps({
                        'status': 'error',
                        'message': f'Failed to call tool {tool_name}: {str(e)}'
                    })}]

            def call(self, tool_name: str, **kwargs):
                """Synchronous wrapper for tool calls"""
                try:
                    logger.info(f"Sandbox calling tool: {tool_name}")

                    if tool_name not in self._tool_map:
                        error_msg = f"Unknown tool: {tool_name}. Available tools: {self._available_tools}"
                        logger.error(error_msg)
                        return [{'type': 'text', 'text': json.dumps({
                            'status': 'error',
                            'message': error_msg,
                            'available_tools': self._available_tools
                        })}]

                    # Get the tool function
                    tool_func = self._tool_map[tool_name]

                    # Run the async function in a new event loop
                    def run_tool():
                        try:
                            # Create new event loop for this thread
                            import asyncio
                            loop = asyncio.new_event_loop()
                            asyncio.set_event_loop(loop)
                            try:
                                result = loop.run_until_complete(tool_func(kwargs))
                                # Convert TextContent to dict format
                                return [{'type': content.type, 'text': content.text} for content in result]
                            finally:
                                loop.close()
                        except Exception as e:
                            logger.error(f"Error running tool {tool_name}: {e}")
                            import traceback
                            return [{'type': 'text', 'text': json.dumps({
                                'status': 'error',
                                'message': f'Tool execution failed: {str(e)}',
                                'traceback': traceback.format_exc()
                            })}]

                    # Execute in thread pool to avoid blocking
                    import concurrent.futures
                    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                        future = executor.submit(run_tool)
                        result = future.result(timeout=30)  # 30 second timeout
                        return result

                except concurrent.futures.TimeoutError:
                    error_msg = f"Tool call {tool_name} timed out after 30 seconds"
                    logger.error(error_msg)
                    return [{'type': 'text', 'text': json.dumps({
                        'status': 'error',
                        'message': error_msg,
                        'error_type': 'timeout'
                    })}]
                except Exception as e:
                    error_msg = f"Failed to call tool {tool_name}: {str(e)}"
                    logger.error(error_msg)
                    import traceback
                    return [{'type': 'text', 'text': json.dumps({
                        'status': 'error',
                        'message': error_msg,
                        'error_type': 'execution_error',
                        'traceback': traceback.format_exc()
                    })}]

            def parse_result(self, result):
                """Parse tool result from TextContent format"""
                if isinstance(result, list) and len(result) > 0:
                    first_item = result[0]
                    if isinstance(first_item, dict) and 'text' in first_item:
                        try:
                            return json.loads(first_item['text'])
                        except json.JSONDecodeError:
                            return first_item['text']
                return result

            def __contains__(self, item):
                """Support 'in' operator for checking method existence"""
                return hasattr(self, item)

        # Return the interface instance
        return MCPToolsInterface(self)

    def _initialize_default_tasks(self):
        """Initialize default background tasks (optional, based on configuration)"""
        try:
            # Load configuration to check if auto-start is enabled
            import json
            import os

            config_path = runtime_settings.data_path('config', 'mcp_config.json')
            if os.path.exists(config_path):
                with open(config_path, 'r') as f:
                    config = json.load(f)

                # Check if there are auto-start tasks configured
                auto_start_tasks = config.get('auto_start_tasks', {})

                for task_id, task_config in auto_start_tasks.items():
                    if task_config.get('enabled', False):
                        task_type = task_config.get('type')
                        parameters = task_config.get('parameters', {})
                        auto_start = task_config.get('auto_start', False)

                        if task_type:
                            existing = self.task_controller.get_task_status(task_id)
                            success = existing is not None or self.task_controller.create_task(task_id, task_type, parameters)
                            if success and auto_start:
                                # Auto-start if configured
                                self.task_controller.start_task(task_id)
                                logger.info(f"Auto-started background task: {task_id}")
                            elif success:
                                logger.info(f"Background task ready: {task_id}")
                            else:
                                logger.warning(f"Failed to create background task: {task_id}")

        except Exception as e:
            logger.warning(f"Failed to initialize default tasks: {e}")

    async def _get_resource_list(self) -> List[Resource]:
        """Get list of available resources from the resources directory"""
        resources = []

        # Get the resources directory path
        resources_dir = os.path.join(os.path.dirname(__file__), 'resources')

        if not os.path.exists(resources_dir):
            logger.warning(f"Resources directory not found: {resources_dir}")
            return resources

        try:
            # Scan the resources directory
            for filename in os.listdir(resources_dir):
                file_path = os.path.join(resources_dir, filename)

                # Skip directories and hidden files
                if os.path.isfile(file_path) and not filename.startswith('.'):
                    # Determine MIME type
                    mime_type, _ = mimetypes.guess_type(filename)
                    if mime_type is None:
                        # Fallback based on file extension
                        if filename.endswith('.wsd') or filename.endswith('.puml'):
                            mime_type = 'text/plain'  # PlantUML as text
                        elif filename.endswith('.md'):
                            mime_type = 'text/markdown'
                        else:
                            mime_type = 'text/plain'

                    # Create resource URI
                    uri = f"file://resources/{filename}"

                    # Create resource object
                    resource = Resource(
                        uri=uri,
                        name=filename,
                        description=f"Resource file: {filename}",
                        mimeType=mime_type
                    )

                    resources.append(resource)
                    logger.info(f"Added resource: {filename} (MIME: {mime_type})")

        except Exception as e:
            logger.error(f"Error scanning resources directory: {e}")

        return resources

    async def _read_resource(self, uri: str) -> List[Dict[str, Any]]:
        """Read a resource by URI and return its content"""
        try:
            # Parse the URI - expected format: file://resources/filename
            if not uri.startswith('file://resources/'):
                raise ValueError(f"Invalid resource URI format: {uri}")

            # Extract filename from URI
            filename = uri[len('file://resources/'):]

            # Security check: prevent directory traversal
            if '..' in filename or filename.startswith('/') or filename.startswith('\\'):
                raise ValueError(f"Invalid filename in URI: {filename}")

            # Get the full file path
            resources_dir = os.path.join(os.path.dirname(__file__), 'resources')
            file_path = os.path.join(resources_dir, filename)

            # Check if file exists
            if not os.path.exists(file_path):
                raise FileNotFoundError(f"Resource not found: {filename}")

            # Read file content
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()

            # Determine MIME type
            mime_type, _ = mimetypes.guess_type(filename)
            if mime_type is None:
                if filename.endswith('.wsd') or filename.endswith('.puml'):
                    mime_type = 'text/plain'
                elif filename.endswith('.md'):
                    mime_type = 'text/markdown'
                else:
                    mime_type = 'text/plain'

            # Return content in MCP format
            return [{
                'type': 'text',
                'text': content,
                'mimeType': mime_type
            }]

        except Exception as e:
            logger.error(f"Error reading resource {uri}: {e}")
            raise

    async def _get_tool_list(self) -> List[Tool]:
        """Return the public tool schemas."""
        return [
            Tool(
                name="send_satellite_ephemeris",
                title="发送一次卫星星历",
                description="单次发送卫星星历数据，包括位置、速度和轨道参数（仅单次发送，除非用户明确要求单次发送，否则请优先使用list_background_tasks获取任务，并通过start_background_task启动星务软件模拟数据发送任务）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "local_or_neighbour": {"type": "integer", "description": "本星(0x55)或邻星(0xAA)标识", "default": 85},
                        "sat_id": {"type": "integer", "description": "卫星ID", "default": 1},
                        "cell_id": {"type": "string", "description": "小区ID (5字节十六进制格式)", "default": "0102030405"},
                        "valid": {"type": "integer", "description": "有效标识 (0x55:有效, 0xAA:无效)", "default": 85},
                        "position_x": {"type": "integer", "description": "X坐标位置 (量纲: 1.3米)", "default": -4628788},
                        "position_y": {"type": "integer", "description": "Y坐标位置 (量纲: 1.3米)", "default": 2121624},
                        "position_z": {"type": "integer", "description": "Z坐标位置 (量纲: 1.3米)", "default": 908050},
                        "speed_x": {"type": "integer", "description": "X速度分量 (量纲: 0.06米/秒)", "default": -47015},
                        "speed_y": {"type": "integer", "description": "Y速度分量 (量纲: 0.06米/秒)", "default": -61615},
                        "speed_z": {"type": "integer", "description": "Z速度分量 (量纲: 0.06米/秒)", "default": -95924},
                        "semi_major_5bytes": {"type": "string", "description": "半长轴 (5字节十六进制格式，单位: 米)", "default": "000344C186"},
                        "eccentricity": {"type": "integer", "description": "偏心率 (无符号整型)", "default": 97504},
                        "perigee_argument": {"type": "integer", "description": "近地点幅角 (单位: rad)", "default": 133902393},
                        "ascending_longitude": {"type": "integer", "description": "升交点经度 (单位: rad)", "default": 256429173},
                        "inclination": {"type": "integer", "description": "倾角 (单位: rad)", "default": 37361370},
                        "mean_anomaly": {"type": "integer", "description": "平近点角 (单位: rad)", "default": 258859089},
                        "continuous_send": {"type": "boolean", "description": "连续发送时返回 task_id，可用 stop_background_task 停止", "default": False},
                        "interval": {"type": "number", "description": "连续发送的间隔 (秒)", "default": 1}
                    }
                }
            ),
            Tool(
                name="send_satellite_quaternion",
                title="发送一次卫星姿态四元数",
                description="单次发送卫星四元数姿态数据和角速度（仅单次发送，除非用户明确要求单次发送，否则请优先使用list_background_tasks获取任务，并通过start_background_task启动星务软件模拟数据发送任务）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "time_subseconds": {"type": "integer", "description": "时间子秒", "default": 4660},
                        "validity": {"type": "integer", "description": "有效性标识 (0x55表示有效)", "default": 85},
                        "quaternion_q0": {"type": "integer", "description": "四元数Q0分量", "default": 1},
                        "quaternion_q1": {"type": "integer", "description": "四元数Q1分量", "default": 0},
                        "quaternion_q2": {"type": "integer", "description": "四元数Q2分量", "default": 0},
                        "quaternion_q3": {"type": "integer", "description": "四元数Q3分量", "default": 0},
                        "angular_velocity_wx": {"type": "number", "description": "X轴角速度分量 (rad/s)", "default": 0.01},
                        "angular_velocity_wy": {"type": "number", "description": "Y轴角速度分量 (rad/s)", "default": -0.02},
                        "angular_velocity_wz": {"type": "number", "description": "Z轴角速度分量 (rad/s)", "default": 0.03},
                        "padding": {"type": "integer", "description": "填充字节", "default": 170},
                        "continuous_send": {"type": "boolean", "description": "连续发送时返回 task_id，可用 stop_background_task 停止", "default": False},
                        "interval": {"type": "number", "description": "发送间隔 (秒)", "default": 1}
                    }
                }
            ),
            Tool(
                name="send_tod_broadcast",
                title="发送一次TOD时间广播",
                description="发送TOD时间日期广播消息（仅单次发送，除非用户明确要求单次发送，否则请优先使用list_background_tasks获取任务，并通过start_background_task启动星务软件模拟数据发送任务）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "cmd_id": {"type": "integer", "description": "命令ID (默认: 0x0000 用于TOD广播)", "default": 0},
                        "integer_seconds": {"type": "integer", "description": "自Unix时间戳起的整数秒 (如未提供则使用当前时间)"},
                        "decimal_seconds": {"type": "integer", "description": "微秒", "default": 0}
                    }
                }
            ),
            Tool(
                name="send_gnss_navigation_parameters",
                title="发送一次GNSS导航电文参数",
                description="发送GNSS导航电文参数，包括时钟参数和电离层模型数据（仅单次发送，除非用户明确要求单次发送，否则请优先使用list_background_tasks获取任务，并通过start_background_task启动星务软件模拟数据发送任务）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "cmd_id": {"type": "integer", "description": "命令码 (0x0a00)", "default": 2560},
                        "toc": {"type": "integer", "description": "参考时刻，单位：秒", "default": 1234567890},
                        "af0": {"type": "integer", "description": "钟差零阶项，单位：秒", "default": 123456},
                        "af1": {"type": "integer", "description": "钟差一阶项，单位：秒/秒", "default": 789},
                        "af2": {"type": "integer", "description": "钟差二阶项，2字节有符号整数，单位：秒/秒²", "minimum": -32768, "maximum": 32767, "default": 12},
                        "alpha0": {"type": "integer", "description": "电离层模型α0参数", "minimum": 0, "maximum": 255, "default": 18},
                        "alpha1": {"type": "integer", "description": "电离层模型α1参数", "minimum": 0, "maximum": 255, "default": 52},
                        "alpha2": {"type": "integer", "description": "电离层模型α2参数", "minimum": 0, "maximum": 255, "default": 86},
                        "alpha3": {"type": "integer", "description": "电离层模型α3参数", "minimum": 0, "maximum": 255, "default": 120},
                        "beta0": {"type": "integer", "description": "电离层模型β0参数", "minimum": 0, "maximum": 255, "default": 154},
                        "beta1": {"type": "integer", "description": "电离层模型β1参数", "minimum": 0, "maximum": 255, "default": 188},
                        "beta2": {"type": "integer", "description": "电离层模型β2参数", "minimum": 0, "maximum": 255, "default": 222},
                        "beta3": {"type": "integer", "description": "电离层模型β3参数", "minimum": 0, "maximum": 255, "default": 240},
                        "continuous_send": {"type": "boolean", "description": "连续发送时返回 task_id，可用 stop_background_task 停止", "default": False},
                        "interval": {"type": "number", "description": "连续发送的间隔 (秒)", "default": 1}
                    }
                }
            ),
            Tool(
                name="request_file_recollection",
                title="请求馈电链路使用UDP协议进行文件补采",
                description="请求馈电链路使用UDP协议进行文件补采",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "file_name": {"type": "string", "description": "要补采的文件名", "default": "ExampleFileName1234567890ABCDEF"}
                    }
                }
            ),
            Tool(
                name="set_file_priority",
                title="设置馈电链路使用UDP协议传输的文件优先级",
                description="设置馈电链路使用UDP协议传输的文件优先级",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "priority_level": {"type": "integer", "minimum": 1, "maximum": 5, "default": 1},
                        "file_type": {
                            "type": "string", "enum": ["data", *file_priority.PRIORITY_FIELDS],
                            "description": "data 兼容默认数处理日志。每次发送全部五项，其他项使用协议工具默认值。",
                            "default": "data",
                        },
                        **{field: {"type": "integer", "minimum": 1, "maximum": 5}
                           for field in file_priority.PRIORITY_FIELDS},
                    }
                }
            ),
            Tool(
                name="query_ftp_transfer_result",
                title="查询FTP文件（主要是重构包）传输结果查询（01DAH）",
                description="查询FTP文件（主要是重构包）传输结果查询（01DAH）并接收UDP应答",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "timeout": {"type": "number", "description": "UDP接收超时时间（秒）", "default": 5.0},
                        "verbose": {"type": "boolean", "description": "启用详细日志", "default": False}
                    }
                }
            ),
            Tool(
                name="send_firmware_download_request",
                title="发送重构包下载请求，即FTP文件下载通知(01D1H)",
                description="检查本机文件后发送 01D1H。建议传 reply_timeout=5 等待 01BF 受理回执，再用 query_ftp_transfer_result 查询传输结果。",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "file_path": {"type": "string", "description": "本机 FTP 文件路径，例如 /firmware/update.bin", "default": "/firmware/update.bin"},
                        "file_size": {"type": "integer", "description": "可选，必须与本机 FTP 文件实际字节数一致，省略时自动读取"},
                        "reply_timeout": {"type": "number", "minimum": 0, "maximum": 300, "default": 0,
                                          "description": "等待 01BF 受理回执的秒数。0 仅发送，超时不代表基站拒绝。"}
                    }
                }
            ),
            Tool(
                name="trigger_plm_send_file_test",
                title="触发PLM（载荷管理单元）测试发文件",
                description="向OAM注入PLM测试命令，触发P_OAM_PLM把测试设备上已存在的本地文件发送给PLM（载荷管理单元）。该工具不上传文件，不触发真实前置文件传输。",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "测试设备上的文件绝对路径，最长63字节；文件需由用户提前放好"
                        }
                    },
                    "required": ["file_path"],
                    "additionalProperties": False
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["success", "error"]},
                        "message": {"type": "string"},
                        "data": {"type": "object"},
                        "timestamp": {"type": "number"}
                    },
                    "required": ["status", "message", "timestamp"]
                }
            ),
            Tool(
                name="trigger_plm_forward_file_test",
                title="模拟SMU触发基带向PLM转发文件",
                description="模拟SMU向基带发送指令，触发基带把/tmp/oam/log/下已由测试人员手工放置的本地文件转发给PLM（载荷管理单元）。可选择PLM转发文件类型(0xB1-0xB7)。不上传文件，不触发真实FTP/SMC前置传输；文件需提前放好。",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "file_name": {
                            "type": "string",
                            "description": "文件名（自动拼到/tmp/oam/log/下）或绝对路径；缺省为/tmp/oam/log/plm_test.bin。文件需由测试人员提前放好"
                        },
                        "file_type": {
                            "type": "integer",
                            "description": "PLM转发文件类型: 0xB1=boot, 0xB2=dtb, 0xB3=kernel, 0xB4=fs, 0xB5=K7, 0xB6=预留, 0xB7=手机B重构。缺省0xB1",
                            "default": 177
                        },
                        "target_ip": {
                            "type": "string",
                            "description": f"OAM板IPv4地址。省略时使用客户端UDP配置，默认 {runtime_settings.DEFAULT_UDP_TARGET_IP}"
                        }
                    },
                    "additionalProperties": False
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["success", "error"]},
                        "message": {"type": "string"},
                        "data": {"type": "object"},
                        "timestamp": {"type": "number"}
                    },
                    "required": ["status", "message", "timestamp"]
                }
            ),
            Tool(
                name="start_satellite_upgrade",
                title="启动卫星基带载荷升级",
                description="启动卫星软件升级流程（重构包下载请求，即01D1H是前置条件）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "version": {"type": "string", "description": "升级版本标识符", "default": "version_1.0_example_data"}
                    }
                }
            ),
            Tool(
                name="query_upgrade_status",
                title="查询升级状态",
                description="发送 340E 查询，建议传 reply_timeout=5 等待 340F。以 upgrade_status.state 判断重构状态。",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "random_string": {"type": "string", "description": "无参数工具的虚拟参数", "default": ""},
                        "reply_timeout": {"type": "number", "minimum": 0, "maximum": 300, "default": 0,
                                          "description": "等待 340F 重构结果应答的秒数。0 仅发送查询。"}
                    },
                    "required": ["random_string"]
                }
            ),
            Tool(
                name="satellite_health_check",
                title="卫星健康检查",
                description="执行卫星通信健康检查",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "target_ip": {"type": "string", "description": "目标IP地址，默认使用 SMU 配置"},
                        "target_port": {"type": "integer", "description": "目标端口号，默认使用 SMU 配置", "minimum": 1, "maximum": 65535}
                    }
                }
            ),
            Tool(
                name="get_simulation_defaults",
                title="查询模拟星务软件即SMU后台任务默认的配置参数",
                description="读取auto_start_tasks任务启动时每个任务对应的默认配置参数信息",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "random_string": {"type": "string", "description": "无参数工具的虚拟参数", "default": ""}
                    },
                    "required": ["random_string"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "操作状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "失败时的错误信息"
                        },
                        "data": {
                            "type": "object",
                            "description": "返回的auto_start_tasks配置",
                            "properties": {
                                "auto_start_tasks": {"type": "object"}
                            }
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "Unix时间戳"
                        }
                    },
                    "required": ["status", "timestamp"],
                    "description": "模拟星务软件即SMU后台任务配置查询结果"
                }
            ),
            Tool(
                name="update_simulation_defaults",
                title="修改模拟星务软件即SMU后台任务默认的配置参数",
                description="修改auto_start_tasks任务启动时每个任务对应的默认配置参数信息，在修改前必须通过get_simulation_defaults查询当前配置",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "auto_start_tasks": {
                            "type": "object",
                            "description": "针对auto_start_tasks的更新，以task_id为键",
                            "additionalProperties": {
                                "type": "object",
                                "properties": {
                                    "enabled": {"type": "boolean"},
                                    "type": {"type": "string", "enum": ["ephemeris", "quaternion", "tod_broadcast", "navigation"]},
                                    "auto_start": {"type": "boolean"},
                                    "parameters": {"type": "object"}
                                }
                            }
                        },
                        "create_missing_tasks": {
                            "type": "boolean",
                            "description": "如任务不存在则创建",
                            "default": True
                        }
                    },
                    "required": ["auto_start_tasks"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "操作状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "updated_tasks": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "已更新的任务ID列表"
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "Unix时间戳"
                        }
                    },
                    "required": ["status", "message", "timestamp"]
                }
            ),
            Tool(
                name="start_background_task",
                title="启动模拟星务软件即SMU数据发送任务（该任务包括星历、姿态、时间同步-TOD、导航电文）",
                description="根据ID启动模拟星务软件即SMU数据发送任务（必须先通过list_background_tasks工具查询所有任务的ID）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "要启动的任务ID"},
                        "replay": {
                            "type": "boolean",
                            "default": False,
                            "description": "仅仿真星历任务，明确要求历史回放时才启用。从首条记录逐秒发送，保留原始时间戳。",
                        }
                    },
                    "required": ["task_id"]
                }
            ),
            Tool(
                name="stop_background_task",
                title="停止模拟星务软件即SMU数据发送任务（该任务包括星历、姿态、时间同步-TOD、导航电文）",
                description="根据ID停止模拟星务软件即SMU数据发送任务（必须先通过list_background_tasks工具查询所有任务的ID）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "要停止的任务ID"}
                    },
                    "required": ["task_id"]
                }
            ),
            Tool(
                name="list_background_tasks",
                title="列出模拟星务软件即SMU数据发送任务（该任务包括星历、姿态、时间同步-TOD、导航电文）",
                description="列出所有模拟星务软件即SMU数据发送任务及其当前状态和ID",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "random_string": {"type": "string", "description": "无参数工具的虚拟参数", "default": ""}
                    },
                    "required": ["random_string"]
                }
            ),
            Tool(
                name="get_task_status",
                title="获取模拟星务软件即SMU数据发送任务状态（该任务包括星历、姿态、时间同步-TOD、导航电文）",
                description="获取特定模拟星务软件即SMU数据发送任务的状态（必须先通过list_background_tasks工具查询所有任务的ID）",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "要查询的任务ID"}
                    },
                    "required": ["task_id"]
                }
            ),
            Tool(
                name="stop_all_background_tasks",
                title="停止所有模拟星务软件即SMU数据发送任务（包括星历、姿态、时间同步-TOD、导航电文）",
                description="停止所有运行中的模拟星务软件即SMU数据发送任务",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "random_string": {"type": "string", "description": "无参数工具的虚拟参数", "default": ""}
                    },
                    "required": ["random_string"]
                }
            ),
            Tool(
                name="schedule_background_task",
                title="定时启动任务 - 模拟星务软件SMU数据发送",
                description="设置一个模拟星务软件SMU数据发送任务，让它在指定时间自动启动运行",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "任务ID"},
                        "task_type": {"type": "string", "description": "任务类型（ephemeris、quaternion、navigation、tod_broadcast）"},
                        "scheduled_time": {"type": "string", "description": "ISO 8601 定时启动时间，建议指定 Z 或时区偏移，省略时按工作站当地时间"},
                        "parameters": {"type": "object", "description": "任务参数（可选）", "default": {}}
                    },
                    "required": ["task_id", "task_type", "scheduled_time"]
                }
            ),
            Tool(
                name="cancel_scheduled_task",
                title="取消定时启动任务 - 模拟星务软件SMU数据发送",
                description="取消一个已设置但还没开始运行的模拟星务软件SMU数据发送定时任务",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string", "description": "要取消的任务ID"}
                    },
                    "required": ["task_id"]
                }
            ),
            Tool(
                name="list_scheduled_tasks",
                title="查看所有定时启动任务 - 模拟星务软件SMU数据发送",
                description="显示所有已设置但还没开始运行的模拟星务软件SMU数据发送定时任务列表",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "random_string": {"type": "string", "description": "无参数工具的虚拟参数", "default": ""}
                    },
                    "required": ["random_string"]
                }
            ),
            Tool(
                name="list_ftp_files",
                description="列出本机 LX10 FTP 目录中的文件路径和字节数，可检查升级包、回传文件和日志。",
                inputSchema={
                    "type": "object",
                    "properties": {"path": {"type": "string", "default": "/firmware"}},
                },
            ),
            Tool(
                name="get_ftp_server_status",
                title="获取FTP服务器状态",
                description="获取FTP服务器的当前状态",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "random_string": {"type": "string", "description": "无参数工具的虚拟参数", "default": ""}
                    },
                    "required": ["random_string"]
                }
            ),
            Tool(
                name="execute_python_code",
                title="执行Python代码",
                description="在受控沙箱环境中执行Python代码(只有用户明确指定使用Python执行任务时才能够调用)",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "code": {"type": "string", "description": "要执行的Python代码。该字符串必须只包含原始Python代码，不带任何额外文本或格式（例如markdown反引号）。"},
                        "timeout": {"type": "number", "description": "执行超时时间（秒）", "default": 30.0},
                        "allow_imports": {"type": "boolean", "description": "允许导入", "default": True}
                    }
                }
            ),
            Tool(
                name="send_fading_slide_trigger_mode",
                title="设置信道模拟仪多径动态滑动播放触发模式",
                description="发送 FADing:SLIDe:TRIGger:MODE 设置信道模拟仪多径动态滑动播放触发模式",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "mode": {
                            "type": "integer",
                            "description": "触发模式值：0-内部触发，1-外部触发，2-GPS触发，3-NTP触发，4-程控触发",
                            "minimum": 0,
                            "maximum": 4
                        }
                    },
                    "required": ["mode"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "description": "操作状态：成功或错误",
                            "enum": ["success", "error"]
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "status_code": {
                            "type": "integer",
                            "description": "设备响应状态码"
                        }
                    },
                    "required": ["status", "message", "status_code"]
                }
            ),
            Tool(
                name="generate_lx10_config",
                title="生成LX10测试计划配置文件",
                description="生成可自定义参数的LX10卫星测试任务配置文件，以下参数为可选参数，如果不传则使用默认值",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "task_count": {
                            "type": "integer",
                            "description": "生成的任务数量",
                            "default": 1,
                            "minimum": 1,
                            "maximum": 30
                        },
                        "start_time_offset": {
                            "type": "integer",
                            "description": "任务开始时间相对当前时间的偏移（秒）",
                            "default": 60,
                            "minimum": 0
                        },
                        "duration_minutes": {
                            "type": "integer",
                            "description": "任务持续时间（分钟）",
                            "default": 10,
                            "minimum": 1,
                            "maximum": 60
                        },
                        "work_modes": {
                            "type": "array",
                            "description": "要启用的工作模式名称列表，可选值包括：REGULAR_NTN_MODE（常规NTN基站模式）, CHANNEL_ALGORITHM_TEST_MODE（信道算法验证模式）, STARLINK_SPECTRUM_MODE（StarLink频谱检测模式）, PENGCHENG_BASEBAND_TEST（鹏城专用基带在轨测试）, KA_PHASED_ARRAY_TEST（星载Ka相控阵天线透传测试）, TERMINAL_SIGNAL_BYPASS_MODE（终端信号透传模式）",
                            "items": {
                                "type": "string",
                                "enum": [
                                    "REGULAR_NTN_MODE",
                                    "CHANNEL_ALGORITHM_TEST_MODE",
                                    "STARLINK_SPECTRUM_MODE",
                                    "PENGCHENG_BASEBAND_TEST",
                                    "KA_PHASED_ARRAY_TEST",
                                    "TERMINAL_SIGNAL_BYPASS_MODE"
                                ]
                            },
                            "default": ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"]
                        },
                        "multi_task_work_modes": {
                            "type": "array",
                            "description": "【仅在task_count > 1时使用】为每个任务单独设置的工作模式列表（二维数组）。外层数组长度必须等于task_count；未提供时，所有任务使用work_modes参数的值。\n示例：当task_count=3时，可设置为：[[\"REGULAR_NTN_MODE\", \"STARLINK_SPECTRUM_MODE\"], [\"STARLINK_SPECTRUM_MODE\"], [\"REGULAR_NTN_MODE\", \"CHANNEL_ALGORITHM_TEST_MODE\"]]，表示任务1同时使用常规NTN模式和StarLink频谱检测模式，任务2仅使用StarLink频谱检测模式，任务3同时使用常规NTN模式和信道算法验证模式",
                            "items": {
                                "type": "array",
                                "items": {
                                    "type": "string",
                                    "enum": [
                                        "REGULAR_NTN_MODE",
                                        "CHANNEL_ALGORITHM_TEST_MODE",
                                        "STARLINK_SPECTRUM_MODE",
                                        "PENGCHENG_BASEBAND_TEST",
                                        "KA_PHASED_ARRAY_TEST",
                                        "TERMINAL_SIGNAL_BYPASS_MODE"
                                    ]
                                },
                                "minItems": 1
                            }
                        },
                        "core_network_mode": {
                            "type": "string",
                            "description": "核心网模式",
                            "enum": ["NO_CORE_NETWORK", "GALAXYSPACE_CORE", "PENGCHENG_CORE", "DUAL_CORE_NETWORK"],
                            "default": "GALAXYSPACE_CORE"
                        },
                        "gateway_longitude": {
                            "type": "number",
                            "description": "信关站经度",
                            "default": 120.958698,
                            "minimum": -180,
                            "maximum": 180
                        },
                        "gateway_latitude": {
                            "type": "number",
                            "description": "信关站纬度",
                            "default": 31.8877,
                            "minimum": -90,
                            "maximum": 90
                        },
                        "gateway_altitude": {
                            "type": "number",
                            "description": "信关站海拔高度",
                            "default": 31.96
                        },
                        "satellite_sideways_angle": {
                            "type": "number",
                            "description": "卫星侧摆角度",
                            "default": 180.1
                        },
                        "dvb_antenna_in_use": {
                            "type": "integer",
                            "description": "所使用的DVB天线编号",
                            "default": 1,
                            "minimum": 0,
                            "maximum": 255
                        },
                        "gaze_wave_positions": {
                            "type": "array",
                            "description": "最多8个波位凝视位置（beam_id, beam_type(0-业务模式, 1-波控模式), enable, 经度，纬度，海拔）",
                            "items": {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 6,
                                "maxItems": 6
                            },
                            "maxItems": 8
                        },
                        "starlink_signal_strength_threshold": {
                            "type": "integer",
                            "description": "StarLink信号强度判断门限值",
                            "default": 0
                        },
                        "starlink_signal_strength_threshold2": {
                            "type": "integer",
                            "description": "StarLink信号强度判断门限值2",
                            "default": 100
                        },
                        "ldpc_ip_test_mode": {
                            "type": "integer",
                            "description": "LDPC IP测试模式: 0-关闭(Off), 1-普通(Normal), 2-鹏城(Pengcheng)",
                            "default": 0,
                            "minimum": 0,
                            "maximum": 2
                        },
                        "polar_algo_select": {
                            "type": "integer",
                            "description": "Polar算法选择: 0-原算法, 1-鹏城算法, 2-对比模式",
                            "default": 0,
                            "minimum": 0,
                            "maximum": 2
                        },
                        "nav_message_enable": {
                            "type": "boolean",
                            "description": "启用导航电文广播",
                            "default": True
                        },
                        "ka_bypass_tx_ch1_to_rx": {
                            "type": "integer",
                            "description": "Ka透传模式：发射通道1到接收通道的映射 (1-4)",
                            "default": 2,
                            "minimum": 1,
                            "maximum": 4
                        },
                        "ka_bypass_tx_ch2_to_rx": {
                            "type": "integer",
                            "description": "Ka透传模式：发射通道2到接收通道的映射 (1-4)",
                            "default": 1,
                            "minimum": 1,
                            "maximum": 4
                        },
                        "ka_bypass_tx_ch3_to_rx": {
                            "type": "integer",
                            "description": "Ka透传模式：发射通道3到接收通道的映射 (1-4)",
                            "default": 1,
                            "minimum": 1,
                            "maximum": 4
                        },
                        "ka_bypass_tx_ch4_to_rx": {
                            "type": "integer",
                            "description": "Ka透传模式：发射通道4到接收通道的映射 (1-4)",
                            "default": 1,
                            "minimum": 1,
                            "maximum": 4
                        },
                        "ka_bypass_ch1_mode": {
                            "type": "integer",
                            "description": "Ka透传模式：通道1工作模式 (0-正常服务模式, 1-透传模式)",
                            "default": 1,
                            "minimum": 0,
                            "maximum": 1
                        },
                        "ka_bypass_ch2_mode": {
                            "type": "integer",
                            "description": "Ka透传模式：通道2工作模式 (0-正常服务模式, 1-透传模式)",
                            "default": 1,
                            "minimum": 0,
                            "maximum": 1
                        },
                        "ka_bypass_ch3_mode": {
                            "type": "integer",
                            "description": "Ka透传模式：通道3工作模式 (0-正常服务模式, 1-透传模式)",
                            "default": 0,
                            "minimum": 0,
                            "maximum": 1
                        },
                        "ka_bypass_ch4_mode": {
                            "type": "integer",
                            "description": "Ka透传模式：通道4工作模式 (0-正常服务模式, 1-透传模式)",
                            "default": 0,
                            "minimum": 0,
                            "maximum": 1
                        },
                        "verbose": {
                            "type": "boolean",
                            "description": "启用详细日志",
                            "default": True
                        }
                    }
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "生成状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "output_path": {
                            "type": "string",
                            "description": "生成的文件路径"
                        },
                        "file_size": {
                            "type": "integer",
                            "description": "生成文件大小（字节）"
                        },
                        "task_count": {
                            "type": "integer",
                            "description": "生成的任务数量"
                        },
                        "work_modes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "启用的工作模式"
                        }
                    },
                    "required": ["status", "message"]
                }
            ),
            Tool(
                name="generate_lx10_config_custom_start",
                title="生成LX10配置文件（指定UTC开始时间）",
                description="生成LX10卫星测试任务配置文件，使用UTC标准时间格式指定任务开始时间（单任务模式）。支持时间格式：'YYYY-MM-DD HH:MM:SS' 或 'YYYY-MM-DD'",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "start_time_utc": {
                            "type": "string",
                            "description": "任务开始时间（UTC格式）。支持两种格式：1) 完整时间 'YYYY-MM-DD HH:MM:SS' (如 '2025-05-15 12:30:00')，2) 仅日期 'YYYY-MM-DD' (如 '2025-05-15'，默认为00:00:00)",
                        },
                        "duration_minutes": {
                            "type": "integer",
                            "description": "任务持续时间（分钟）",
                            "default": 10,
                            "minimum": 1,
                            "maximum": 1440
                        },
                        "work_modes": {
                            "type": "array",
                            "description": "要启用的工作模式名称列表",
                            "items": {
                                "type": "string",
                                "enum": [
                                    "REGULAR_NTN_MODE",
                                    "CHANNEL_ALGORITHM_TEST_MODE",
                                    "STARLINK_SPECTRUM_MODE",
                                    "PENGCHENG_BASEBAND_TEST",
                                    "KA_PHASED_ARRAY_TEST",
                                    "TERMINAL_SIGNAL_BYPASS_MODE"
                                ]
                            },
                            "default": ["REGULAR_NTN_MODE", "STARLINK_SPECTRUM_MODE"]
                        },
                        "core_network_mode": {
                            "type": "string",
                            "description": "核心网模式",
                            "enum": ["NO_CORE_NETWORK", "GALAXYSPACE_CORE", "PENGCHENG_CORE", "DUAL_CORE_NETWORK"],
                            "default": "GALAXYSPACE_CORE"
                        },
                        "gateway_longitude": {
                            "type": "number",
                            "description": "信关站经度",
                            "default": 120.958698,
                            "minimum": -180,
                            "maximum": 180
                        },
                        "gateway_latitude": {
                            "type": "number",
                            "description": "信关站纬度",
                            "default": 31.8877,
                            "minimum": -90,
                            "maximum": 90
                        },
                        "gateway_altitude": {
                            "type": "number",
                            "description": "信关站海拔高度（米）",
                            "default": 31.96
                        },
                        "satellite_sideways_angle": {
                            "type": "number",
                            "description": "卫星侧摆角度（度）",
                            "default": 180.1
                        },
                        "dvb_antenna_in_use": {
                            "type": "integer",
                            "description": "所使用的DVB天线编号",
                            "default": 1,
                            "minimum": 0,
                            "maximum": 255
                        },
                        "gaze_wave_positions": {
                            "type": "array",
                            "description": "最多8个波位凝视位置 [beam_id, beam_type, enable, longitude, latitude, altitude]",
                            "items": {
                                "type": "array",
                                "items": {"type": "number"},
                                "minItems": 6,
                                "maxItems": 6
                            },
                            "maxItems": 8
                        },
                        "starlink_signal_strength_threshold": {
                            "type": "integer",
                            "description": "StarLink信号强度判断门限值（下限）",
                            "default": 0
                        },
                        "starlink_signal_strength_threshold2": {
                            "type": "integer",
                            "description": "StarLink信号强度判断门限值（上限）",
                            "default": 100
                        },
                        "ldpc_ip_test_mode": {
                            "type": "integer",
                            "description": "LDPC IP测试模式: 0-关闭, 1-普通, 2-鹏城",
                            "default": 0,
                            "minimum": 0,
                            "maximum": 2
                        },
                        "polar_algo_select": {
                            "type": "integer",
                            "description": "Polar算法选择: 0-原算法, 1-鹏城算法, 2-对比模式",
                            "default": 0,
                            "minimum": 0,
                            "maximum": 2
                        },
                        "nav_message_enable": {
                            "type": "boolean",
                            "description": "启用导航电文广播",
                            "default": True
                        },
                        "verbose": {
                            "type": "boolean",
                            "description": "启用详细日志输出",
                            "default": True
                        }
                    },
                    "required": ["start_time_utc"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "生成状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "output_path": {
                            "type": "string",
                            "description": "生成的配置文件路径"
                        },
                        "file_size": {
                            "type": "integer",
                            "description": "生成文件大小（字节）"
                        },
                        "start_time_utc": {
                            "type": "string",
                            "description": "任务开始时间（UTC格式）"
                        },
                        "start_time_beidou_seconds": {
                            "type": "integer",
                            "description": "任务开始时间（北斗秒）"
                        },
                        "end_time_beidou_seconds": {
                            "type": "integer",
                            "description": "任务结束时间（北斗秒）"
                        },
                        "duration_minutes": {
                            "type": "integer",
                            "description": "任务持续时间（分钟）"
                        },
                        "work_modes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "启用的工作模式"
                        },
                        "time_validation": {
                            "type": "object",
                            "description": "时间格式验证结果"
                        }
                    },
                    "required": ["status", "message"]
                }
            ),
            Tool(
                name="generate_lx10_config_custom_multi",
                title="生成LX10配置文件（多任务自定义计划）",
                description="根据JSON计划生成最多30个任务的LX10配置，支持UTC时间或偏移、自动串联间隔以及默认模板继承。",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "tasks": {
                            "type": "array",
                            "description": "任务列表（必填），每个元素描述一个任务，可覆盖defaults中的字段",
                            "minItems": 1,
                            "maxItems": 30,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "task_name": {"type": "string", "description": "任务名称（可选）"},
                                    "start_time_utc": {"type": "string", "description": "绝对UTC开始时间 'YYYY-MM-DD HH:MM:SS' 或 'YYYY-MM-DD'"},
                                    "start_offset_minutes": {"type": "number", "description": "相对base_start_utc的开始时间偏移（分钟）"},
                                    "end_time_utc": {"type": "string", "description": "绝对UTC结束时间（可选）"},
                                    "end_offset_minutes": {"type": "number", "description": "相对开始时间的结束偏移（分钟，可替代duration）"},
                                    "duration_minutes": {"type": "integer", "description": "任务持续时间（分钟）", "minimum": 1, "maximum": 1440},
                                    "work_modes": {
                                        "type": "array",
                                        "items": {
                                            "type": "string",
                                            "enum": [
                                                "REGULAR_NTN_MODE",
                                                "CHANNEL_ALGORITHM_TEST_MODE",
                                                "STARLINK_SPECTRUM_MODE",
                                                "PENGCHENG_BASEBAND_TEST",
                                                "KA_PHASED_ARRAY_TEST",
                                                "TERMINAL_SIGNAL_BYPASS_MODE"
                                            ]
                                        }
                                    },
                                    "core_network_mode": {
                                        "type": "string",
                                        "enum": ["NO_CORE_NETWORK", "GALAXYSPACE_CORE", "PENGCHENG_CORE", "DUAL_CORE_NETWORK"]
                                    },
                                    "gateway_longitude": {"type": "number", "minimum": -180, "maximum": 180},
                                    "gateway_latitude": {"type": "number", "minimum": -90, "maximum": 90},
                                    "gateway_altitude": {"type": "number"},
                                    "satellite_sideways_angle": {"type": "number"},
                                    "dvb_antenna_in_use": {"type": "integer", "minimum": 0, "maximum": 255},
                                    "gaze_wave_positions": {
                                        "type": "array",
                                        "description": "最多8个波位：[beam_id, beam_type, enable(bool/int), longitude, latitude, altitude]",
                                        "maxItems": 8,
                                        "items": {
                                            "type": "array",
                                            "minItems": 6,
                                            "maxItems": 6,
                                            "items": {"type": ["number", "boolean"]}
                                        }
                                    },
                                    "ldpc_ip_test_mode": {"type": "integer", "minimum": 0, "maximum": 2},
                                    "polar_algo_select": {"type": "integer", "minimum": 0, "maximum": 2},
                                    "starlink_signal_strength_threshold": {"type": "integer"},
                                    "starlink_signal_strength_threshold2": {"type": "integer"},
                                    "nav_message_enable": {"type": "boolean"}
                                }
                            }
                        },
                        "defaults": {
                            "type": "object",
                            "description": "共享默认值，单个任务未覆盖时生效（字段同tasks项）"
                        },
                        "base_start_utc": {
                            "type": "string",
                            "description": "偏移和自动串联的基准UTC时间；未提供时使用当前时间"
                        },
                        "auto_chain": {
                            "type": "boolean",
                            "description": "若任务缺少开始时间，则在前一任务结束后自动串联",
                            "default": True
                        },
                        "chain_gap_minutes": {
                            "type": "number",
                            "description": "自动串联任务之间的间隔（分钟）",
                            "default": 0
                        },
                        "output_path": {
                            "type": "string",
                            "description": "输出文件路径",
                            "default": board_access.board_config_file()
                        },
                        "verbose": {
                            "type": "boolean",
                            "description": "启用详细日志",
                            "default": True
                        }
                    },
                    "required": ["tasks"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {"type": "string", "enum": ["success", "error"]},
                        "message": {"type": "string"},
                        "output_path": {"type": "string"},
                        "file_size": {"type": "integer"},
                        "task_count": {"type": "integer"},
                        "auto_chain": {"type": "boolean"},
                        "chain_gap_minutes": {"type": "number"},
                        "timestamp": {"type": "number"}
                    },
                    "required": ["status", "message", "timestamp"]
                }
            ),
            Tool(
                name="verify_lx10_config",
                title="验证（读取、检查）LX10测试计划配置文件内容",
                description="解析并验证(读取、检查)LX10测试计划配置文件内容，显示详细的任务信息包括工作模式、时间安排和参数",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "file_path": {
                            "type": "string",
                            "description": "LX10配置文件路径",
                            "default": board_access.board_config_file()
                        }
                    }
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "验证状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "file_path": {
                            "type": "string",
                            "description": "验证的文件路径"
                        },
                        "config_content": {
                            "type": "string",
                            "description": "解析的配置内容（成功时）"
                        },
                        "error_details": {
                            "type": "string",
                            "description": "错误详情（失败时）"
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "验证完成的Unix时间戳"
                        }
                    },
                    "required": ["status", "message", "file_path", "timestamp"]
                }
            ),
            Tool(
                name="collect_logs_by_hardware_async",
                description="按硬件板卡收集日志",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "hardware_list": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["BPO1-D2000_1", "BPO1-D2000_3", "BPO3-D2000_1"]
                            },
                            "description": "硬件板卡名称列表，items必须是以上enum当中的硬件板卡，大小写与名字必须完全匹配",
                            "minItems": 1
                        },
                        "current_time": {
                            "type": "string",
                            "pattern": "^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}$",
                            "description": "当前时间字符串（格式：YYYY-MM-DD HH:MM:SS）"
                        },
                        "issue_description": {
                            "type": "string",
                            "description": "问题简述，如果用户未提供需要询问，否则请不要调用该函数",
                            "minLength": 1
                        },
                        "environment_info": {
                            "type": "string",
                            "description": "环境信息，如果用户未提供需要询问，否则请不要调用该函数",
                            "minLength": 1
                        },
                        "service_name": {
                            "type": "string",
                            "description": "服务名称，从模型上下文中的‘名字’获取并填入即可",
                            "minLength": 1
                        },
                        "sftp_username": {
                            "type": "string",
                            "description": "SFTP username override. The workstation profile is used by default.",
                        },
                        "sftp_password": {
                            "type": "string",
                            "description": "SFTP password override. The workstation profile is used by default.",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "本机日志归档输出目录，省略时使用客户端的 ftp_data/logs"
                        },
                        "project_code": {
                            "type": "string",
                            "description": "日志所属项目代号，写入 metadata.json，上传到日志平台时以此归类（不再按 oam/stack 日志类型区分）",
                            "default": "oam_lx10"
                        }
                    },
                    "required": ["hardware_list", "current_time", "issue_description", "environment_info", "service_name"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["running", "rejected", "success", "error"],
                            "description": "任务创建状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "task_id": {
                            "type": ["string", "null"],
                            "description": "异步任务ID"
                        },
                        "expected_filename": {
                            "type": "string",
                            "description": "日志包文件名。日志上传成功后设备端日志将自动删除；研发或测试人员可根据此文件名在日志平台中检索"
                        },
                        "timeout_minutes": {
                            "type": "integer",
                            "description": "任务超时时间（分钟）"
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "任务创建时间戳"
                        }
                    },
                    "required": ["status", "message", "task_id", "timestamp"]
                }
            ),
            Tool(
                name="collect_logs_by_software_async",
                description="按软件组件收集日志",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "software_list": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": ["STACK_CUCP", "CUUP_OAM", "STACK_CUUP", "DU_OAM", "STACK_DU", "DVB_OAM", "MAIN_OAM"]
                            },
                            "description": "软件组件名称列表，其中：MIAN_OAM为主控板运行的OAM、DVB为DVB馈电中运行的OAM。items必须是以上enum当中的组件，大小写与名字必须完全匹配",
                            "minItems": 1
                        },
                        "current_time": {
                            "type": "string",
                            "pattern": "^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}$",
                            "description": "当前时间字符串（格式：YYYY-MM-DD HH:MM:SS）"
                        },
                        "issue_description": {
                            "type": "string",
                            "description": "问题简述，如果用户未提供需要询问，根据用户上下文摘取相关信息",
                            "minLength": 1
                        },
                        "environment_info": {
                            "type": "string",
                            "description": "环境信息，如果用户未提供需要询问，根据用户上下文摘取相关信息",
                            "minLength": 1
                        },
                        "service_name": {
                            "type": "string",
                            "description": "研发定为人员，从模型上下文中提供的‘名字’获取并填入即可，若没有则根据用户上下文摘取相关信息",
                            "minLength": 1
                        },
                        "sftp_username": {
                            "type": "string",
                            "description": "SFTP username override. The workstation profile is used by default.",
                        },
                        "sftp_password": {
                            "type": "string",
                            "description": "SFTP password override. The workstation profile is used by default.",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "本机日志归档输出目录，省略时使用客户端的 ftp_data/logs"
                        },
                        "project_code": {
                            "type": "string",
                            "description": "日志所属项目代号，写入 metadata.json，上传到日志平台时以此归类（不再按 oam/stack 日志类型区分）",
                            "default": "oam_lx10"
                        }
                    },
                    "required": ["software_list", "current_time", "issue_description", "environment_info", "service_name"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["running", "rejected", "success", "error"],
                            "description": "任务创建状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "task_id": {
                            "type": ["string", "null"],
                            "description": "异步任务ID"
                        },
                        "expected_filename": {
                            "type": "string",
                            "description": "日志包文件名。日志上传成功后设备端日志将自动删除；研发人员可根据此文件名在日志平台中检索"
                        },
                        "timeout_minutes": {
                            "type": "integer",
                            "description": "任务超时时间（分钟）"
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "任务创建时间戳"
                        }
                    },
                    "required": ["status", "message", "task_id", "timestamp"]
                }
            ),
            Tool(
                name="collect_all_logs_async",
                description="异步收集系统中所有可用的日志",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "current_time": {
                            "type": "string",
                            "pattern": "^\\d{4}-\\d{2}-\\d{2} \\d{2}:\\d{2}:\\d{2}$",
                            "description": "当前时间字符串（格式：YYYY-MM-DD HH:MM:SS）"
                        },
                        "sftp_username": {
                            "type": "string",
                            "description": "SFTP username override. The workstation profile is used by default.",
                        },
                        "sftp_password": {
                            "type": "string",
                            "description": "SFTP password override. The workstation profile is used by default.",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "本机日志归档输出目录，省略时使用客户端的 ftp_data/logs"
                        },
                        "project_code": {
                            "type": "string",
                            "description": "日志所属项目代号，写入 metadata.json，上传到日志平台时以此归类（不再按 oam/stack 日志类型区分）",
                            "default": "oam_lx10"
                        }
                    },
                    "required": ["current_time"]
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["running", "rejected", "success", "error"],
                            "description": "任务创建状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "task_id": {
                            "type": ["string", "null"],
                            "description": "异步任务ID"
                        },
                        "expected_filename": {
                            "type": "string",
                            "description": "日志包文件名。日志上传成功后设备端日志将自动删除；研发人员可根据此文件名在日志平台中检索"
                        },
                        "timeout_minutes": {
                            "type": "integer",
                            "description": "任务超时时间（分钟）"
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "任务创建时间戳"
                        }
                    },
                    "required": ["status", "message", "task_id", "timestamp"]
                }
            ),
            Tool(
                name="get_version_info",
                title="获取系统版本信息",
                description="读取并返回系统组件运行版本信息。无需参数，默认读取 /opt/running_versions。",
                inputSchema={
                    "type": "object"
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "调用状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "data": {
                            "type": "object",
                            "description": "版本信息数据",
                            "properties": {
                                "status": {"type": "string", "enum": ["available", "unavailable", "error"]},
                                "raw_content": {"type": ["string", "null"]},
                                "message": {"type": ["string", "null"]},
                                "error_message": {"type": ["string", "null"]}
                            }
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "时间戳"
                        }
                    }
                }
            ),
            Tool(
                name="get_log_components_info",
                description="获取可用于日志收集的硬件和软件组件信息",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "description": "无需参数"
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "查询状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "状态消息"
                        },
                        "components_info": {
                            "type": "object",
                            "properties": {
                                "hardware_boards": {
                                    "type": "array",
                                    "items": {
                                        "type": "string"
                                    },
                                    "description": "可用的硬件板卡名称"
                                },
                                "software_components": {
                                    "type": "array",
                                    "items": {
                                        "type": "string"
                                    },
                                    "description": "可用的软件组件名称"
                                },
                                "hardware_to_software_mapping": {
                                    "type": "object",
                                    "description": "硬件板卡到软件组件的映射"
                                },
                                "software_details": {
                                    "type": "object",
                                    "description": "每个软件组件的详细信息"
                                }
                            },
                            "required": ["hardware_boards", "software_components", "hardware_to_software_mapping", "software_details"],
                            "description": "组件信息"
                        },
                        "timestamp": {
                            "type": "number",
                            "description": "信息获取的Unix时间戳"
                        }
                    },
                    "required": ["status", "message", "components_info", "timestamp"]
                }
            ),
            Tool(
                name="role_process_admin",
                description="通过SSH批量管理CUCP/CUUP/DU/DVB服务器上的固定业务（OAM和协议栈）进程(杀进程/拉起/重启/状态查询)。注意：OAM进程一定会存在在所有类型的服务器上",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "server_id": {
                            "type": "string",
                            "enum": ["cucp", "cuup", "du", "dvb"],
                            "description": "逻辑服务器ID"
                        },
                        "action": {
                            "type": "string",
                            "enum": ["kill_all", "start_all", "restart_all", "status_all"],
                            "description": "要执行的操作"
                        }
                    },
                    "required": ["server_id", "action"],
                    "additionalProperties": False
                },
                outputSchema={
                    "type": "object",
                    "properties": {
                        "status": {
                            "type": "string",
                            "enum": ["success", "error"],
                            "description": "执行结果状态"
                        },
                        "message": {
                            "type": "string",
                            "description": "失败时的错误信息"
                        },
                        "data": {
                            "type": "object",
                            "description": "详细的SSH执行结果和每个进程的状态"
                        }
                    },
                    "required": ["status"]
                }
            ),
        ]
