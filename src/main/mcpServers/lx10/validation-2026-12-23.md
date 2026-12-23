# 灵犀 10 本地 MCP 联调记录

2026 年 12 月 23 日，RavenClient 本地 MCP 1.0.4，macOS ARM64。

**模拟基站联调通过，可以进入真板并行验收。建议保留 HTTP 服务作为回退路径，直到真板验收和旧调用方迁移完成。** 本轮没有修改 `lx10-oam`，没有部署或重启 nr-test 上的业务服务，也没有对真实基站执行升级或进程操作。

## 覆盖范围

对照版本为 `lx10-oam` 的 `master_lx10`，提交 `745f5fa`。在隔离副本中启动 `Test_Framework/Satellite_McpServer/main_http.py`，关闭自动任务与 FTP 监听，通过 HTTP JSON-RPC 读取工具和资源列表。对需要发包的旧工具拦截 UDP 发送，使用固定时刻和合成参数获取对照报文。

| 检查项        | 结果                                                                                                                                                        |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| HTTP 公开工具 | 34/34 在本地提供同名工具。154 个顶层参数的名称和类型都保留，必填项一致。部分默认值、可选参数和校验规则有变化                                                |
| 资源          | 两端均提供 `SoftwareUpgradeFtp-SMUToDP.wsd`，可通过 MCP 读取。文本仅末尾换行有差异                                                                          |
| 报文          | 11 个 HTTP 调用和 1 个旧版 FTP 查询构包函数共 12 组样本。统一按 UTC 固定时间后，长度与逐字节比较全部一致                                                    |
| 本地工具      | nr-test 模拟基站上调用 40/40。新增可发现的工具包括 FTP 查询、服务状态、目录列表，以及本地 MCP 的状态、重启、停止                                            |
| 文件传输      | Electron 文件传输工具下载并准备测试文件。nr-test 经被动 FTP 读取并回传 1,048,832 字节，原始数据、取回数据和回传数据一致                                     |
| 配置与日志    | 三种配置生成方式均写入模拟板，文件各 325 字节，两端哈希匹配。按硬件、按软件和全量采集均生成含日志的压缩包                                                   |
| 客户端集成    | Electron 41.3.0 独立用户目录加载 1.0.3 后切换至 1.0.4，旧文件仍可读。实测 MCPService、文件传输服务、升级包上传、日志列表及下载。关闭托管 MCP 后拒绝继续放包 |
| 运行控制      | 核验连续发送、定时触发和取消、更新默认值、任务停止、FTP 停止和重启。占用监听端口时能报告失败，释放后可恢复                                                  |

40 项按工具名统计，包含相同工具的多次正反向调用。另一个内置服务 `@raven/file-transfer` 的三个文件操作单独验证，不计入 40 项。未逐项穷举全部参数组合。

### 旧工具与本地对应关系

| 功能            | 本地同名工具                                                                                                                                      |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| 星务数据        | `send_satellite_ephemeris`、`send_satellite_quaternion`、`send_tod_broadcast`、`send_gnss_navigation_parameters`                                  |
| 文件和 PLM      | `request_file_recollection`、`set_file_priority`、`send_firmware_download_request`、`trigger_plm_send_file_test`、`trigger_plm_forward_file_test` |
| 重构与健康      | `start_satellite_upgrade`、`query_upgrade_status`、`satellite_health_check`                                                                       |
| 仿真参数        | `get_simulation_defaults`、`update_simulation_defaults`                                                                                           |
| 后台任务        | `start_background_task`、`stop_background_task`、`list_background_tasks`、`get_task_status`、`stop_all_background_tasks`                          |
| 计划任务        | `schedule_background_task`、`cancel_scheduled_task`、`list_scheduled_tasks`                                                                       |
| 脚本与信道模拟  | `execute_python_code`、`send_fading_slide_trigger_mode`                                                                                           |
| 配置            | `generate_lx10_config`、`generate_lx10_config_custom_start`、`generate_lx10_config_custom_multi`、`verify_lx10_config`                            |
| 日志            | `collect_logs_by_hardware_async`、`collect_logs_by_software_async`、`collect_all_logs_async`、`get_log_components_info`                           |
| 版本与进程      | `get_version_info`、`role_process_admin`                                                                                                          |
| 本地另列的 6 项 | `query_ftp_transfer_result`、`get_ftp_server_status`、`list_ftp_files`、`satellite_mcp_status`、`satellite_mcp_restart`、`satellite_mcp_shutdown` |

旧版分发器已有 `query_ftp_transfer_result`，但未把它放进 HTTP 的 `tools/list`。本地把它公开给助手。旧版的 HTTP 路由和健康检查 URL 不在本地启动，依赖这些 URL 的程序需要改接 stdio 或客户端工具。升级包来源仍可使用普通 HTTP(S) 下载。

## 接入基站

在 RavenClient 的“设置 → MCP → LX10 Satellite OAM”填写实际网络配置，保存并启动。仅使用一个托管 LX10 实例。新版默认助手关联 LX10 和 `@raven/file-transfer`，已有助手保留原选择。若需从聊天中准备升级包，请为相应助手启用这两项。

| 环境变量                                             | 取值和用途                                                                                                              |
| ---------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `RAVEN_LX10_DEVICE_IP`                               | 基站地址。SMU 和 M3 分开时用 `RAVEN_LX10_SMU_IP`、`RAVEN_LX10_M3_IP` 分别指定                                           |
| `RAVEN_LX10_SOURCE_IP`                               | 工作站连接基站的网卡地址。核对板端 SMC 回送地址 `g_smcIp` 指向这台工作站                                                |
| `RAVEN_LX10_FTP_BIND_IP`                             | 使用同一张工作站网卡，未配置时新档案不启动 FTP。文件页面在未配置本地监听时仍兼容历史文件主机，切换前务必填写            |
| `RAVEN_LX10_FTP_ANONYMOUS_IP`                        | 当前板端程序使用匿名 FTP。仅填写板端实际发起连接的单个 IP，未配置时新档案关闭匿名。匿名仅可读 `/firmware`、写 `/upload` |
| `RAVEN_LX10_FTP_USERNAME`、`RAVEN_LX10_FTP_PASSWORD` | 给客户端升级包和日志页面使用的独立具名账号，不能用板端匿名账号代替                                                      |
| 其他                                                 | SSH、SFTP、主机密钥、分板地址、配置路径和 SCPI 按 [README](README.md) 配置。使用环境自己的凭据                          |

真板代码 `P_OAM_Udp.h` 和 `P_OAM_Udp_SMC.c` 指定被动 FTP、匿名账号和 TCP 10002。工作站还需允许板端访问被动数据端口，默认 TCP 60000–60005。SMU、M3 接收端口默认分别为 UDP 10030、3001，工作站回复端口默认 UDP 10031。使用受控测试网络，FTP 明文传输，来源 IP 限制不能替代身份认证。不要把模拟器地址和临时端口固化到真板档案。

### 如何判断文件传输与重构

1. 用 `get_ftp_server_status` 查看本机监听。用 `ftp_upload_file` 传入本地绝对路径 `localFilePath`，或用 `download_and_upload_file` 传入 URL。两个工具都只准备文件。后者的结果在 `upload` 中。
2. 用 `list_ftp_files` 核对 `/firmware` 下的文件。把 `remotePath` 作为 `send_firmware_download_request` 的 `file_path`，传入 `reply_timeout=5` 等待受理。可省略 `file_size`，指定时必须和文件实际大小相同。
3. 受理后用 `query_ftp_transfer_result` 检查 `data.ftp_status`。板端 `g_ftpResult` 是全局状态，不含文件标识，下一次传输刚开始时可能仍是上一次的结果。一次只传一个包，核对本次 FTP 读取及板端实际文件，再判断是否允许重构。
4. 只有明确授权后才能调用 `start_satellite_upgrade`。用 `query_upgrade_status` 传入 `random_string=""`、`reply_timeout=5`，读取 `upgrade_status.state`，最后核对实际运行版本。两处 `reply_timeout` 默认均为 0，兼容旧版只发请求的行为。超时时先核实设备状态，避免重复通知。

| 回包                | 含义                                                                   |
| ------------------- | ---------------------------------------------------------------------- |
| `01BF` 下载通知应答 | `00` 受理，`11` 拒绝。尚不能证明文件传完                               |
| `01DB` 传输结果     | `00` 进行中，`11` 成功，`FF` 失败                                      |
| `340F` 重构结果     | `22` 初始，`11` 进行中，`00` 成功，`FF` 失败。其余码保留原值并报告未知 |

模拟器验证了受理、拒绝、无应答、其他指令回包、错误校验和、未知状态，以及发通知后文件消失导致 FTP 550 并返回 `FF`。另外验证了越界路径、长度和大小错误、非指定来源匿名登录、匿名读取日志和配置、匿名覆盖固件等拒绝路径。

## 行为变化

- 星历和四元数按板端的 UTC 2006 年起点生成。实时 Excel 星历匹配 UTC 当前时间加 3 秒，旧样本已过期。仿真时可显式传入 `task_id="ephemeris_default", replay=true`，使用历史时间戳。真板应换成有效数据。
- 星历、四元数和导航连续发送返回任务 ID，支持停止。TOD 通过 `tod_broadcast_default` 连续发送，实测 500 毫秒间隔能正确跨秒。固定 TOD 的无时区时间按 UTC 解释，定时任务的无时区启动时间仍按工作站当地时间解释。
- 旧 `set_file_priority` 的 `file_type` 和 `priority_level` 原来与底层参数不符。为了保持默认报文字节，暂将 `data` 映射为数处理日志。每次会发全部五项，未给出的项目使用默认值。真板上优先显式填写 `digital_process_log`、`remote_sensing_file`、`spectrum_noise_file`、`history_telemetry`、`feedlink_telemetry`。
- 旧日志默认目录映射到本地 `ftp_data/logs`。脚本只能使用本地受限 Python 接口和允许的工具。旧脚本如依赖服务器路径、系统模块或其他 MCP，需要单独迁移。
- `satellite_mcp_status` 表示本机进程状态，`satellite_health_check` 检查 SMU 查询应答。基站连通与 FTP 服务可用需分别判断。

## 验证与退役条件

nr-test 仅运行临时、非特权、只读的模拟容器。模拟器使用临时端口接收 UDP、SSH/SFTP 和 SCPI，按工作站 UDP 10031 和 TCP 10002 回连。SSH 只记录进程操作并返回模拟数据，配置只落入临时目录。真实射频、真实板卡刷写、重启和切换后的运行版本均未验证。未操作完整图形界面，未验证其他平台。

| 验证                                                                     | 结果                                                      |
| ------------------------------------------------------------------------ | --------------------------------------------------------- |
| `python -m pytest -q test_http_compatibility.py test_desktop_mcp_e2e.py` | 7 项通过。UTC、上海、纽约分别验证对照报文和源码端到端流程 |
| `LX10_MCP_E2E_EXECUTABLE` 指向 ZIP 解出的原生程序                        | 5 项通过，另有 Python 依赖弃用警告                        |
| `yarn build:check`                                                       | TypeScript、国际化、130 个测试文件中的 1,582 项测试均通过 |
| 改动文件 ESLint 与 Prettier                                              | 零错误，90 条已有日志使用警告，格式通过                   |
| `electron-vite build` 使用独立输出目录                                   | 主进程、预加载和界面构建通过，未制作签名安装包            |

原生包 SHA-256 为 `333b6f3c8a32b7b1e0ff7ddca138beb933853e0df35c55295b197160eeade07d`。测试文件往返 SHA-256 为 `dd7e5c49d123e860c8bb7016bada722b5d0baa37ef8b19d5e270cf2a3000c31d`。ZIP 只含本地 MCP，配套文件传输改动需要本次 RavenClient 代码。

下线前应先迁移仍访问 HTTP 地址的调用方，在受控真板上验证回送地址、文件校验、日志、配置及获批的升级和重启后版本。并行验收时让旧服务保持可回退，避免两个发送端同时控制同一块板。若出现异常，先停止本机任务与 FTP，再恢复原来的回送配置与调用方。
