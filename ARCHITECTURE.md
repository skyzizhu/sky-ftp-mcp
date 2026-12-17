# CC Team FTP 开发与维护

## 工具调用路径

Windows 使用 PyInstaller 单文件构建。launcher 根据参数分流，无参数启动 Tk 设置，`--mcp` 进入 stdio，`--http` 启动本机 HTTP。保留控制台引导程序以继承 Agent 的标准输入输出管道。设置器复制 sys.executable 对应的原始 EXE 路径，临时解压目录仅用于内置资源。

| 模块 | 职责 | 变更时重点检查 |
|---|---|---|
| server | 注册 MCP 工具、声明参数和操作风险、启动 stdio 或本机 HTTP | 工具名称与默认值兼容、HTTP 鉴权 |
| service | 每次加载站点、校验权限、管理连接、记录审计结果 | 未授权操作在连接前失败，错误中不回传凭据 |
| approval | 保存短时单次预览，向 MCP 客户端或本机 Windows 请求确认 | 确认期间不占用 FTP 连接，执行前再次校验站点和源快照 |
| files、streams | 校验路径和冲突、规划传输、执行操作、计算摘要 | 预览无写入、根目录保护、目标不覆盖、失败时清理 |
| transport | 对接 FTP、显式和隐式 FTPS、SFTP | 证书或主机指纹不匹配时停止，统一目录元数据 |
| terms | 本机 Excel 导入、冲突检查、词条归一化与等价匹配 | 词表不入索引，匹配不改真实路径，配置不得作为传输文件，测试用虚构词条 |
| search、metadata、versions | 扫描和复核、日期与大小筛选、统计、版本候选 | 查询范围、缺失字段、分页与部分覆盖 |
| index_db、maintenance | SQLite 迁移和失效、后台任务、定时调度 | 旧库升级、跨进程任务协调、停止和恢复 |
| config、setup、index_panel | 配置和系统凭据、站点设置、Agent 接入、索引管理 | 保存失败恢复、过期异步结果、表单与服务一致 |
| tray、app_icon | Windows 设置窗口单实例、托盘事件、图标 | 原生消息仅入队，由 Tk 主循环处理。仅关闭隐藏时注册托盘，复制 Tk 窗口图标，恢复或退出时注销。app_icon 仅供 EXE 文件使用。服务与自检不注册托盘 |

## 扩展和故障定位

1. 增加文件操作时，先在 files 实现校验和预览。所有实际远程写入都要记录受影响路径。service 在退出操作时统一使相关目录索引失效，包括部分成功的目录创建。移动必须同时记录源和目标。
2. 在 service.ACTIONS 注册操作及其权限，再在 server 声明参数和风险。不要向客户端暴露内部方法名分发接口。使用独立站点账号和服务端目录隔离。预览到执行之间存在并发窗口。
3. 新增索引字段时更新 index_db 的建表和迁移逻辑。用 SQLite 的 user_version 区分版本，在事务中迁移，确保第二次打开不重复执行。扫描期间网络请求在写事务外执行。统计从同一快照读取总数、分组和排名，返回前复核列出的具体路径。
4. 如搜索遗漏，先查站点、路径、过滤规则、索引范围与任务状态，再核对服务器权限和修改时间。若网络操作中断，先查实际源和目标状态再决定是否重试。审计日志仅用于判断站点、操作类别和异常类型。

## 从源码运行

Python 3.11+。在源码目录下创建并激活虚拟环境，运行 `python -m pip install .`，再运行 `ftp-mcp-setup`。图形界面需要 Tk 和系统凭据库，Linux 需要 Secret Service。非 Windows 系统提供源码，未经过平台实测。命令行入口为 `ftp-mcp`。无桌面环境可参考 sites.example.json 创建 sites.json 并在运行服务的进程环境中提供密码。不要把真实密码写入 JSON。

## 验证和发布

在干净的 Windows x64 Python 3.12 虚拟环境运行 `python -m pip install -r requirements-windows.lock`。测试应使用临时 FTP_MCP_HOME 和回环服务。运行 `python -m pytest -q`、`python -m tests.benchmark_index`，另设 TEST_SETUP_GUI=1 分进程运行 Tk 用例。测试覆盖普通和加密协议、权限、移动、传输失败、索引迁移与后台任务。

发布时核对 pyproject.toml 和 ftp_mcp/__init__.py 的版本。推送后核对远端提交，从该提交导出干净目录，在目录内依次运行 `python -m PyInstaller --noconfirm team.spec` 和 `python release.py OUTPUT --binary-only --commit COMMIT`。OUTPUT 替换为新的输出目录，COMMIT 使用完整提交号。核对 SHA256SUMS.txt 和 BUILD.txt。用单独目录里的 CC Team FTP.exe 运行 `--self-test`，将 TEST_EXE 设为该 EXE 的绝对路径，复跑 test_bridge、test_encrypted、test_http 和 test_standalone。只向员工分发已验证的 EXE。
