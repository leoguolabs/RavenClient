# LX10 stdio MCP for RavenClient

RavenClient owns this MCP's tool handlers, protocol code, assets, tests, and native package builder. The desktop launches the installed executable over stdio. The executable uses the workstation's direct network connection for device operations. RavenAIService publishes and distributes the versioned ZIP.

## Build and test

Use Python 3.11 or newer on the operating system and architecture that will run the package. Run the following commands from `RavenClient/src/main/mcpServers/lx10`.

```sh
python -m pip install -r requirements_desktop.txt pytest pytest-asyncio
python -m pytest -q test_desktop_mcp_e2e.py
python build_desktop_bundle.py --version 1.0.3 --output lx10-desktop-1.0.3.zip
```

`yarn dev` and the desktop packaging hook stage the native ZIP automatically. Native builds use `RAVEN_LX10_BUILD_PYTHON` or system Python with the requirements above, and can use `uv` to provision the build environment. For cross-packaging, place trusted native ZIPs of the bundled version in `RAVEN_LX10_BUNDLE_DIR` under names such as `darwin-x64.zip`. Each installer includes its own target. RavenClient verifies the embedded archive and extracts the executable into its local cache on first use, including before sign-in.

Set `LX10_MCP_E2E_EXECUTABLE` to the extracted `server` or `server.exe` to exercise the native release with the same test. The test uses loopback UDP, FTP, TCP, and SSH/SFTP fixtures.

## Configure the workstation

Set these variables in the LX10 entry under RavenClient **Settings → MCP**. Configure the board with the corresponding workstation UDP reply endpoint and FTP account.

SMU and M3 UDP commands default to `172.77.245.1`. A command's explicit target takes priority over its channel address, followed by `RAVEN_LX10_DEVICE_IP` and the built-in default.

| Variables | Use |
| --- | --- |
| `RAVEN_LX10_DEVICE_IP`, `RAVEN_LX10_SOURCE_IP` | Optional board address override and the workstation's direct network address |
| `RAVEN_LX10_SMU_IP`, `RAVEN_LX10_M3_IP`, `RAVEN_LX10_SMU_SOURCE_IP`, `RAVEN_LX10_M3_SOURCE_IP` | Optional addresses for each UDP channel |
| `RAVEN_LX10_SMU_PORT`, `RAVEN_LX10_M3_PORT`, `RAVEN_LX10_SMU_REPLY_PORT` | Device receive ports and workstation reply port. Defaults are 10030, 3001, and 10031 |
| `RAVEN_LX10_FTP_BIND_IP`, `RAVEN_LX10_FTP_PORT` | Workstation FTP listener, with a default port of 10002 |
| `RAVEN_LX10_FTP_USERNAME`, `RAVEN_LX10_FTP_PASSWORD` | Named account used by the board |
| `RAVEN_LX10_SSH_HOST`, `RAVEN_LX10_SSH_PORT`, `RAVEN_LX10_SSH_USERNAME`, `RAVEN_LX10_KNOWN_HOSTS` | Main board access and trusted host keys |
| `RAVEN_LX10_SSH_KEY_FILE` or `RAVEN_LX10_SSH_PASSWORD` | Board SSH authentication |
| `RAVEN_LX10_CUUP_IP`, `RAVEN_LX10_DU_IP`, `RAVEN_LX10_DVB_IP` | Board addresses for logs and process management |
| `RAVEN_LX10_CONFIG_REMOTE_PATH` | Board path for generated configuration, defaulting to `/mnt/data/xml/lx10cfg.dat` |
| `RAVEN_LX10_SCPI_IP`, `RAVEN_LX10_SCPI_PORT`, `RAVEN_LX10_SCPI_SOURCE_IP` | Channel emulator TCP endpoint and workstation source address |

`satellite_mcp_status` reports the workstation data directory. FTP files and simulation inputs live under its `ftp_data` folder. The data directory persists across catalog updates.
