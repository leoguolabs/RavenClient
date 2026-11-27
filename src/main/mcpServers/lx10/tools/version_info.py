import os
import logging
from typing import Dict
from .board_access import board_sftp
from .runtime_settings import desktop

# Configure module logger
logger = logging.getLogger(__name__)

def get_version_info(version_file_path: str = "/opt/running_versions") -> Dict:
    """
    @brief Read system component version information from a version file.

    @param version_file_path The file path containing running version information.
    @return A dictionary with status and file content or error details.

    Details:
    - When the version file exists, returns {status: 'available', raw_content: <file_text>}.
    - When the file is missing, returns {status: 'unavailable', message: 'Version file does not exist'}.
    - On unexpected errors, returns {status: 'error', error_message: <exception_message>}.
    """
    result: Dict = {}

    try:
        if desktop():
            with board_sftp() as sftp, sftp.open(version_file_path, "rb") as file:
                return {"status": "available", "raw_content": file.read().decode("utf-8")}

        if not os.path.exists(version_file_path):
            logger.warning(f"Version file not found: {version_file_path}")
            result["status"] = "unavailable"
            result["message"] = "Version file does not exist"
            return result

        # Read the entire file content
        with open(version_file_path, "r", encoding="utf-8") as f:
            content = f.read()

        result["status"] = "available"
        result["raw_content"] = content
        logger.info(f"Successfully read version information from {version_file_path}")

    except FileNotFoundError:
        return {"status": "unavailable", "message": "Version file does not exist"}
    except Exception as e:
        logger.warning(f"Error reading version info from {version_file_path}: {str(e)}")
        result["status"] = "error"
        result["error_message"] = str(e)

    return result
