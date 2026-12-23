# LX10 stdio MCP for RavenClient

RavenClient owns this MCP's tool handlers, protocol code, assets, tests, and native package builder. The desktop launches the installed executable over stdio. The executable uses the workstation's direct network connection for device operations. RavenAIService publishes and distributes the versioned ZIP.

## Build and test

Use Python 3.11 or newer on the operating system and architecture that will run the package. Run the following commands from `RavenClient/src/main/mcpServers/lx10`.

```sh
python -m pip install -r requirements_desktop.txt pytest pytest-asyncio
python -m pytest -q test_http_compatibility.py test_desktop_mcp_e2e.py
python build_desktop_bundle.py --version 1.0.4 --output lx10-desktop-1.0.4.zip
```

`yarn dev` and the desktop packaging hook stage the native ZIP automatically. Native builds use `RAVEN_LX10_BUILD_PYTHON` or system Python with the requirements above, and can use `uv` to provision the build environment. For cross-packaging, place trusted native ZIPs of the bundled version in `RAVEN_LX10_BUNDLE_DIR` under names such as `darwin-x64.zip`. Each installer includes its own target. RavenClient verifies the embedded archive and extracts the executable into its local cache on first use, including before sign-in.

`test_http_baseline.json` records the names, parameter types, required parameters and synthetic packet hashes from `lx10-oam` at `745f5fa`. The compatibility test runs offline. Keep this baseline independent of the local implementation.

Set `LX10_MCP_E2E_EXECUTABLE` to the extracted `server` or `server.exe` to exercise the native release with the same test. The test uses loopback UDP, FTP, TCP, and SSH/SFTP fixtures.

## Configure the workstation

Set these variables in the LX10 entry under RavenClient **Settings → MCP**. Use the board’s configured SMC destination as the workstation address. The address in the board configuration determines where UDP replies and FTP connections go.

SMU and M3 UDP commands default to `172.77.245.1`. A command's explicit target takes priority over its channel address, followed by `RAVEN_LX10_DEVICE_IP` and the built-in default.

| Variables                                                                                         | Use                                                                                                           |
| ------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------- |
| `RAVEN_LX10_DEVICE_IP`, `RAVEN_LX10_SOURCE_IP`                                                    | Optional board address override and the workstation's direct network address                                  |
| `RAVEN_LX10_SMU_IP`, `RAVEN_LX10_M3_IP`, `RAVEN_LX10_SMU_SOURCE_IP`, `RAVEN_LX10_M3_SOURCE_IP`    | Optional addresses for each UDP channel                                                                       |
| `RAVEN_LX10_SMU_PORT`, `RAVEN_LX10_M3_PORT`, `RAVEN_LX10_SMU_REPLY_PORT`                          | Device receive ports and workstation reply port. Defaults are 10030, 3001, and 10031                          |
| `RAVEN_LX10_FTP_BIND_IP`, `RAVEN_LX10_FTP_PORT`                                                   | Workstation FTP listener, with a default port of 10002                                                        |
| `RAVEN_LX10_FTP_USERNAME`, `RAVEN_LX10_FTP_PASSWORD`                                              | Named account for the desktop package and log views, or a simulator using named FTP                           |
| `RAVEN_LX10_FTP_ANONYMOUS_IP`                                                                     | Optional exact source IP of a board that requires anonymous FTP. Leave unset to disable it in a fresh profile |
| `RAVEN_LX10_SSH_HOST`, `RAVEN_LX10_SSH_PORT`, `RAVEN_LX10_SSH_USERNAME`, `RAVEN_LX10_KNOWN_HOSTS` | Main board access and trusted host keys                                                                       |
| `RAVEN_LX10_SSH_KEY_FILE` or `RAVEN_LX10_SSH_PASSWORD`                                            | Board SSH authentication                                                                                      |
| `RAVEN_LX10_CUUP_IP`, `RAVEN_LX10_DU_IP`, `RAVEN_LX10_DVB_IP`                                     | Board addresses for logs and process management                                                               |
| `RAVEN_LX10_CONFIG_REMOTE_PATH`                                                                   | Board path for generated configuration, defaulting to `/mnt/data/xml/lx10cfg.dat`                             |
| `RAVEN_LX10_SCPI_IP`, `RAVEN_LX10_SCPI_PORT`, `RAVEN_LX10_SCPI_SOURCE_IP`                         | Channel emulator TCP endpoint and workstation source address                                                  |

`satellite_mcp_status` reports the workstation data directory. FTP files and simulation inputs live under its `ftp_data` folder. The data directory persists across catalog updates.

## Transfer files without an HTTP MCP server

1. Start one managed LX10 instance and enable `@raven/file-transfer` for the assistant. New default assistants include both. Existing assistants keep their tool selections.
2. Bind FTP to the workstation’s device-facing interface. Use a dedicated named account for the package and log views. For the stock LX10 image, additionally set `RAVEN_LX10_FTP_ANONYMOUS_IP` to the board’s actual FTP source address. The board uses passive FTP on TCP 10002. Allow the board to reach the passive ports, normally TCP 60000–60005. Use a trusted, isolated network. FTP is unencrypted.
3. Check `get_ftp_server_status` for `running`, `host`, `port`, and `anonymous_board_ip`. The anonymous board can retrieve files from `/firmware` and write to `/upload`. It cannot retrieve logs or configuration. FTP stays off until configured.
4. Call `ftp_upload_file` with an absolute `localFilePath`, or `download_and_upload_file` with an HTTP(S) `url`. The latter returns the staging result under `upload`. These operations publish a file locally. They do not contact the board. Check `remotePath` and `fileSize` against `list_ftp_files` before sending the notification.
5. Pass the returned path as `file_path` to `send_firmware_download_request`. Omit `file_size` to use the actual byte count. Use `reply_timeout=5` to wait up to five seconds for the 01BF acknowledgement. If it times out, check the board before resending.
6. Inspect `query_ftp_transfer_result` → `data.ftp_status`. A successful query can report a failed transfer. The board exposes one global result without a file identifier. Serialize transfers and verify the file on the board before an authorized upgrade.
7. Only start an upgrade with explicit authorization. `query_upgrade_status` with `reply_timeout=5` reads `upgrade_status.state` from 340F. Both optional reply timeouts default to zero to preserve send-only callers.

The file-transfer MCP requires a running managed LX10 instance and never uploads to a fallback host. The older file views still honor the migrated file host when no local bind address is present. Configure a local bind address before using these views.

## Time and tasks

Ephemeris and attitude packets use the board’s UTC epoch of 2006-01-01. Real-time Excel ephemeris follows UTC plus three seconds. The bundled data is historical. On a simulator, use `start_background_task` with `task_id="ephemeris_default"` and `replay=true` to preserve its original timestamps. The TOD simulation interprets a fixed start without a timezone as UTC. Scheduled starts without a timezone use workstation local time. Include an offset or Z when scheduling across hosts.

Continuous ephemeris, quaternion and navigation calls return a task ID. Pass it to `stop_background_task` to stop sending. For continuous TOD, start `tod_broadcast_default`. See the [Chinese verification report](validation-2026-12-23.md) for coverage and rollout limits.
