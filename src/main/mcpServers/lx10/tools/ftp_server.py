#!/usr/bin/env python3

import os
import threading
import logging
from pyftpdlib.authorizers import DummyAuthorizer
from pyftpdlib.handlers import FTPHandler
from pyftpdlib.servers import FTPServer

logger = logging.getLogger("satellite-ftp-server")

# Configure pyftpdlib logger to only show WARNING and above (reduce INFO level FTP session logs)
pyftpdlib_logger = logging.getLogger("pyftpdlib")
pyftpdlib_logger.setLevel(logging.WARNING)

if __package__:
    from .runtime_settings import data_path, desktop, port_setting
else:
    from runtime_settings import data_path, desktop, port_setting


class SatelliteFTPServer:
    """FTP Server for satellite file transfers"""

    def __init__(self, host="0.0.0.0", port=10002, ftp_directory=None, *, anonymous=True):
        self.host = host
        self.port = port
        self.ftp_directory = ftp_directory or self._setup_default_directory()
        self.server = None
        self.server_thread = None
        self.running = False
        self.users = []
        self.anonymous = anonymous

    def add_user(self, username, password, perm="elradfmwM", homedir=None):
        """Add a named FTP user to be created when the server starts"""
        if not username or not password:
            return
        self.users.append({
            "username": username,
            "password": password,
            "perm": perm,
            "homedir": homedir or self.ftp_directory
        })

    def _setup_default_directory(self):
        """Setup default FTP directory structure"""
        # Create FTP root directory in the project
        ftp_root = str(data_path("ftp_data"))

        # Create directory structure
        directories = [
            ftp_root,
            os.path.join(ftp_root, "upload"),
            os.path.join(ftp_root, "download"),
            os.path.join(ftp_root, "firmware"),
            os.path.join(ftp_root, "config"),
            os.path.join(ftp_root, "telemetry"),
            os.path.join(ftp_root, "logs"),
            os.path.join(ftp_root, "ephemeris_sim_data")
        ]

        for directory in directories:
            os.makedirs(directory, exist_ok=True)
            logger.info(f"Created/verified FTP directory: {directory}")

        # Create some example files
        self._create_example_files(ftp_root)

        return ftp_root

    def _create_example_files(self, ftp_root):
        """Create some example files for testing"""
        example_files = [
            ("download/README.txt", "This is the download directory for satellite files.\n"),
            ("firmware/firmware_info.txt", "Firmware packages will be stored here.\n"),
            ("config/config_info.txt", "Configuration files directory.\n"),
            ("telemetry/telemetry_info.txt", "Telemetry data files directory.\n"),
            ("logs/logs_info.txt", "Log files directory.\n")
        ]

        for file_path, content in example_files:
            full_path = os.path.join(ftp_root, file_path)
            if not os.path.exists(full_path):
                try:
                    with open(full_path, 'w') as f:
                        f.write(content)
                    logger.info(f"Created example file: {full_path}")
                except Exception as e:
                    logger.warning(f"Failed to create example file {full_path}: {e}")

    def start_server(self):
        """Start the FTP server in a separate thread"""
        if self.running:
            logger.warning("FTP server is already running")
            return False

        try:
            # Create authorizer for anonymous access
            authorizer = DummyAuthorizer()

            # Add anonymous user with read/write permissions
            if self.anonymous:
                authorizer.add_anonymous(homedir=self.ftp_directory, perm="elradfmwM")

            for u in self.users:
                try:
                    authorizer.add_user(
                        u["username"],
                        u["password"],
                        homedir=u["homedir"],
                        perm=u["perm"]
                    )
                except Exception as e:
                    logger.warning(f"Failed to add FTP user '{u.get('username','')}': {e}")

            # Create FTP handler
            handler = FTPHandler
            handler.authorizer = authorizer

            # Set custom banner
            handler.banner = "Satellite MCP FTP Server ready for file transfers."

            permit_foreign = True
            masquerade_addr = os.getenv('FTP_MASQUERADE_ADDRESS', None)

            # Set passive ports range from configuration
            # Load configuration to get passive ports range
            config_path = data_path('config', 'mcp_config.json')
            passive_start, passive_end = 60000, 60005  # Default values

            try:
                import json
                if os.path.exists(config_path):
                    with open(config_path, 'r') as f:
                        config = json.load(f)
                    ftp_config = config.get('ftp_server', {})
                    passive_ports = ftp_config.get('passive_ports', {})
                    passive_start = passive_ports.get('start', 60000)
                    passive_end = passive_ports.get('end', 60005)
                    # Read foreign address and masquerade settings
                    permit_foreign = ftp_config.get('permit_foreign_addresses', not desktop())
                    if not masquerade_addr:
                        masquerade_addr = ftp_config.get('masquerade_address', None)
            except Exception as e:
                logger.warning(f"Failed to load passive ports config: {e}")

            handler.passive_ports = range(passive_start, passive_end + 1)
            logger.info(f"FTP passive ports configured: {passive_start}-{passive_end}")

            # Apply permit_foreign_addresses and masquerade_address
            try:
                handler.permit_foreign_addresses = bool(permit_foreign)
                if masquerade_addr:
                    handler.masquerade_address = masquerade_addr
                    logger.info(f"FTP masquerade address set to: {masquerade_addr}")
                logger.info(f"FTP permit foreign addresses: {handler.permit_foreign_addresses}")
            except Exception as e:
                logger.warning(f"Failed to apply foreign address/masquerade settings: {e}")

            # Create FTP server
            self.server = FTPServer((self.host, self.port), handler)

            # Set max connections
            self.server.max_cons = 256
            self.server.max_cons_per_ip = 5

            # Start server in a separate thread
            self.server_thread = threading.Thread(
                target=self._run_server,
                name="FTPServerThread",
                daemon=True
            )
            self.running = True
            self.server_thread.start()

            logger.info(f"FTP server started on {self.host}:{self.port}")
            logger.info(f"FTP root directory: {self.ftp_directory}")
            if self.anonymous:
                logger.info("FTP server accepts anonymous connections")
            if self.users:
                logger.info(f"FTP server also has {len(self.users)} named account(s) configured")

            return True

        except Exception as e:
            logger.error(f"Failed to start FTP server: {e}")
            self.running = False
            return False

    def _run_server(self):
        """Run the FTP server - internal method"""
        try:
            logger.info("FTP server thread started, serving forever...")
            self.server.serve_forever()
        except Exception as e:
            logger.error(f"FTP server error: {e}")
        finally:
            self.running = False
            logger.info("FTP server thread terminated")

    def stop_server(self):
        """Stop the FTP server"""
        if not self.running:
            logger.info("FTP server is not running")
            return

        try:
            if self.server:
                logger.info("Stopping FTP server...")
                self.server.close_all()
                self.running = False

                # Wait for server thread to finish
                if self.server_thread and self.server_thread.is_alive():
                    self.server_thread.join(timeout=5)

                logger.info("FTP server stopped successfully")
        except Exception as e:
            logger.error(f"Error stopping FTP server: {e}")

    def get_status(self):
        """Get FTP server status"""
        return {
            'running': self.running,
            'host': self.host,
            'port': self.port,
            'ftp_directory': self.ftp_directory,
            'thread_alive': self.server_thread.is_alive() if self.server_thread else False
        }

# Global FTP server instance
ftp_server_instance = None

def create_desktop_ftp_server():
    """Bind a file root and accounts explicitly configured for the workstation."""
    import json

    ftp_config = json.loads(data_path("config", "mcp_config.json").read_text(encoding="utf-8")).get("ftp_server", {})
    host = os.environ.get("RAVEN_LX10_FTP_BIND_IP") or ftp_config.get("host")
    if not ftp_config.get("enabled", True) or not host:
        return None
    port = port_setting("RAVEN_LX10_FTP_PORT", ftp_config.get("port", 10002))
    ftp_root = ftp_config.get("ftp_directory") or str(data_path("ftp_data"))
    server = SatelliteFTPServer(host, port, ftp_root, anonymous=ftp_config.get("anonymous", False))
    username = os.environ.get("RAVEN_LX10_FTP_USERNAME") or ftp_config.get("username")
    password = os.environ.get("RAVEN_LX10_FTP_PASSWORD") or ftp_config.get("password")
    if username and password:
        server.add_user(username, password)
    if not server.users and not server.anonymous:
        raise ValueError("Configure a desktop FTP account or explicitly allow anonymous access")
    return server


def get_ftp_server():
    """Get the global FTP server instance"""
    global ftp_server_instance
    if ftp_server_instance is None:
        ftp_server_instance = SatelliteFTPServer()
    return ftp_server_instance

def start_ftp_server(host="0.0.0.0", port=10002, ftp_directory=None):
    """Start the global FTP server"""
    global ftp_server_instance
    if ftp_server_instance is None:
        ftp_server_instance = SatelliteFTPServer(host, port, ftp_directory)
    return ftp_server_instance.start_server()

def stop_ftp_server():
    """Stop the global FTP server"""
    global ftp_server_instance
    if ftp_server_instance:
        ftp_server_instance.stop_server()

def get_ftp_server_status():
    """Get FTP server status"""
    global ftp_server_instance
    if ftp_server_instance:
        return ftp_server_instance.get_status()
    return {'running': False, 'message': 'FTP server not initialized'}

def main():
    """Test the FTP server standalone"""
    import time

    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    logger.info("Starting standalone FTP server test...")

    # Create and start FTP server
    ftp_server = SatelliteFTPServer()

    if ftp_server.start_server():
        logger.info("FTP server started successfully")
        try:
            # Keep running until keyboard interrupt
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Received keyboard interrupt")
        finally:
            ftp_server.stop_server()
    else:
        logger.error("Failed to start FTP server")

if __name__ == "__main__":
    main()
