# CC Team FTP 工具参考

[返回使用指南](README.md) · [功能示例](#站内全局搜索) · [索引更新](#索引何时更新) · [权限和边界](#权限和边界)

这里使用工具名和命名参数展示调用方式。日常使用时可以直接用自然语言向 Agent 描述任务。示例中的 `cc-ftp` 是站点别名，请换成你在设置器中保存的名称。

## 工具和参数

除 `ftp_list_servers` 外，每个工具都需要 `server` 站点别名。远程 `/` 指向配置的根目录。远程和本地路径均用 `/` 分隔，禁止 `..` 和 Windows 盘符。本地路径必须是专用传输目录下的相对路径。传输文件时给出完整目标名，目录传输给出新目录名。

| 工具 | 主要参数与行为 |
|---|---|
| `ftp_list_servers` | 站点别名、协议和权限 |
| `ftp_test_connection` | 登录并列举根目录，返回条目数 |
| `ftp_list` | path 默认 /，kind 可选 all、dir、file，offset 初始 0，limit 为 1 到 250 |
| `ftp_search_files` | query、path、match、extension、in_path，可按大小和修改时间筛选与排序 |
| `ftp_search_directories` | query 必填，path 限定搜索范围，in_path 控制是否搜索完整路径 |
| `ftp_get_tree` | path、max_depth、dirs_only，返回带相对深度的目录树 |
| `ftp_find_versions` | filename 为标题或文件名，match 可选 contains 或 exact |
| `ftp_statistics` | path、query、extension、group_by、top_n，汇总指定范围内的索引记录 |
| `ftp_index_status` | path，查看本机索引及最近一次后台任务的状态 |
| `ftp_refresh_index` | path、seconds、restart、background，按需重查或续扫 |
| `ftp_cancel_refresh` | job_id，请求停止当前后台刷新并保留进度 |
| `ftp_stat` | path，读取单项信息，时间和大小依赖服务器 |
| `ftp_read_file` | path，encoding 默认 utf-8-sig，可选 gb18030，最多前 64 KiB |
| `ftp_upload_file` | local_path、remote_path，远端父目录必须已存在 |
| `ftp_download_file` | remote_path、local_path，可创建本地父目录，expected_sha256 可选。本机 stdio 模式仅在 include_local_path=true 且下载成功时返回 local_absolute_path，HTTP、预览和默认调用均不返回绝对路径 |
| `ftp_upload_directory` | local_path、remote_path，包含空文件夹 |
| `ftp_download_directory` | remote_path、local_path，下载指定远程子目录 |
| `ftp_create_directory` | path，parents 默认 true |
| `ftp_create_file` | path，仅新建空文件 |
| `ftp_move` | source、destination_dir，保留原名，默认预览 |
| `ftp_rename` | source、target，完整的新路径，支持 dry_run |
| `ftp_delete` | path、kind 为 file 或 dir，目录必须为空，支持 dry_run |

上传和下载均支持 `dry_run`。目录默认 true，文件默认 false。预览只检查路径、目标冲突和已知大小，不验证全部写入权限。每次最多 5000 项、32 层、2 GiB。大目录可能超过客户端超时。传输中断可能留下已完成文件、空目录或临时文件。检查结果后选择新名称重试。FTP 上传先写同目录临时文件再改名，需要列举、写入、改名及显示隐藏文件的权限。服务器不支持 MLSD 时尝试常见 Unix / Windows LIST 格式，不识别的格式会报错。

## 文件和目录移动

在「站点与权限」开启「上传、新建、移动和改名」，保存后生效。移动使用服务器的改名操作，保留目录中的整个子树，支持同站点内已有的目标目录。不能移动根目录、移入自身子目录、合并目录或覆盖已有目标。服务器可能限制跨卷操作，失败后不会自动复制和删除。

| 需求 | 调用示例 |
|---|---|
| 预览文件移动，保留文件名 | `ftp_move(server="cc-ftp", source="/待整理/报告.pdf", destination_dir="/归档")` |
| 预览整个目录移动 | `ftp_move(server="cc-ftp", source="/项目/验收材料", destination_dir="/归档")` |
| 核对预览后请求执行 | `ftp_move(server="cc-ftp", source="/项目/验收材料", destination_dir="/归档", dry_run=false, preview_id="上一次预览返回的值")` |
| 同时移动和改名，先预览 | `ftp_rename(server="cc-ftp", source="/待整理/报告.pdf", target="/归档/验收报告.pdf", dry_run=true)` |

### 预览和确认

1. 移动、改名、删除、整目录上传和下载默认 `dry_run=true`。先展示站点、具体路径和操作影响。返回 `executed=false` 时尚未执行，不能当作成功。
2. 用户要求继续时，调用同一工具，保留原参数并传入 `preview_id` 和 `dry_run=false`。不要向用户索要预览编号。编号仅在原进程有效，最多保留 128 项，5 分钟内只可提交一次。失败、取消和超时都需重新预览。
3. 有 MCP 表单能力时由客户端向用户确认，客户端如拒绝或出错则停止。没有表单能力时 Windows 使用本地确认窗口，默认拒绝。其他系统请使用支持表单的客户端。不得自动接受确认。
4. 确认后服务端重新检查权限、站点配置、路径冲突和可用的源元数据。目录传输按清单比对名称、类型、大小及可用修改时间。移动目录按目录项检查，不逐个读取子文件。元数据不能证明内容未变，FTP 操作也不构成原子事务。

## 站内全局搜索

一个站点对应一个授权根目录。默认从该站点的 `/` 递归查找，也可以用 `path` 缩小范围。查询只使用文件名、目录名和元数据，不下载或检索文件正文。多个站点需分别查询，结果保留站点别名，不能只按文件名合并。工具通过 stdio 和本机 Streamable HTTP 提供。

| 需求 | 调用示例 |
|---|---|
| 找出文件名含“验收”和“方案”的 Word 或 PDF 文件 | `ftp_search_files(server="cc-ftp", query="验收 方案", extension="docx,pdf")` |
| 查找项目目录内名称匹配的文件，按修改时间倒序 | `ftp_search_files(server="cc-ftp", path="/项目", query="*园区*.docx", match="glob", sort="modified")` |
| 文件夹写了项目名、文件名只有“验收”时 | `ftp_search_files(server="cc-ftp", query="智慧园区 验收", in_path=true)` |
| 查找名称完全匹配的文件夹 | `ftp_search_directories(server="cc-ftp", query="交付材料", match="exact")` |
| 列出指定目录下两层子目录 | `ftp_get_tree(server="cc-ftp", path="/项目", max_depth=2, dirs_only=true)` |
| 查找同一标题的不同版本 | `ftp_find_versions(server="cc-ftp", filename="建设方案V2.docx", path="/项目")` |
| 从所有层级查找至少 100 MiB 的文件，最大的排在前面 | `ftp_search_files(server="cc-ftp", min_size=104857600, sort="size", order="desc", limit=5)` |
| 查找北京时间 12 月 15 日修改的文件 | `ftp_search_files(server="cc-ftp", modified_after="2026-12-15T00:00:00+08:00", modified_before="2026-12-16T00:00:00+08:00", sort="modified")` |
| 统计所有演示文稿，按一级目录分组 | `ftp_statistics(server="cc-ftp", extension="ppt,pptx", group_by="directory")` |
| 统计文件数和已知字节数，找出最大的五个文件 | `ftp_statistics(server="cc-ftp", group_by="none", top_n=5)` |
| 查看目录索引状态 | `ftp_index_status(server="cc-ftp")` |
| 在后台续扫大站点 | `ftp_refresh_index(server="cc-ftp", background=true)` |
| 停止指定后台任务 | `ftp_cancel_refresh(server="cc-ftp", job_id="从 job.job_id 复制")` |
| 建立索引，或继续未完成的扫描 | `ftp_refresh_index(server="cc-ftp", seconds=10)` |
| 立即重查同事刚改动的目录 | `ftp_refresh_index(server="cc-ftp", path="/项目", restart=true)` |

示例采用工具名与命名参数表示，站点和路径换成实际值。文件和目录搜索默认按名称匹配，忽略大小写，空格分隔的关键词必须同时命中。输入通配符时指定 `match="glob"`，星号代表任意长度，问号代表单个字符。`in_path=true` 改为匹配完整站内路径。仅筛选扩展名可用 `query="*"` 配合 `match="glob"` 和 `extension="pdf"`。默认按路径排序。按时间排序依赖服务器能否提供修改时间。

目录树采用平铺的 `entries`，每项包含站内路径和相对深度。直接子项为第 1 层，默认展示 3 层。站点最多扫描 64 层。

### 代号与别名

`ftp_search_files`、`ftp_search_directories`、`ftp_find_versions` 和 `ftp_statistics` 的可选参数 `use_mapping` 默认开启。普通检索先识别词表中的完整词条，再按空格组合其他关键词。全半角、大小写和词条内部空白按规范化后的值匹配。包含关系优先取最长词，短英文代号不匹配更长的连续英数编号。精确与通配符模式不展开。

例如 `ftp_search_files(server="cc-ftp",query="XY 验收",in_path=true)` 在文件名或目录里匹配同组写法，同时要求包含“验收”。统计和版本仅匹配文件名，若项目只出现在目录中，先找到真实目录，再用 `path` 限定。一个文件在同一次查询中只计一次。操作目标路径永远不做代号替换。

有检索词时查看返回的 `term_mapping`。若为 `applied`，至少一个词匹配本机词表。`unmatched` 表示没有对应词条，`not_configured` 表示没有导入，`literal` 表示请求关闭扩展或使用精确、通配符模式。要保留原分词逻辑并关闭映射，可传 `use_mapping=false`。更新词表后从第一页重新查。

### 版本与统计

`ftp_find_versions` 支持完整文件名、标题或部分标题。例如“能耗监测”能找到“1.0.2 《园区能耗监测规范》 技术组 0121.docx”。可识别前置版本号、V2、V10、第3版、年月日、修订稿、定稿等标记。指定扩展名时限制格式。默认优先列出完整标题命中，再按规范化标题分组。使用 `match="exact"` 只查规范化后完全一致的标题。根据 `match_basis` 区分完整和部分标题，按 `version_group` 区分候选组，组内按数字版本、修改时间降序。保留原文件名和 `version_hint`。同名文件可能来自不同项目，正式版本需核实内容和审批状态。

`ftp_search_files` 可省略 query。支持 `sort="path"|"name"|"size"|"modified"`，默认按路径或名称升序、大小或时间降序，`order="asc"|"desc"` 可更改方向。未知值排在最后，同值按路径升序。搜索和统计共用筛选条件。

- `min_size`、`max_size` 按字节计算，包含两端。修改时间范围包含 `modified_after`、不包含 `modified_before`。日期或未带时区的时间按 UTC 解释，查询本地自然日请传入带时差的当天和次日零点。
- 部分 FTP 只提供 LIST，可能缺少修改时间。缺少所需字段时无法判定是否符合筛选条件，这些记录不计入匹配数。留意 `metadata_unavailable` 和 `coverage`。
- `ftp_statistics` 按指定目录递归汇总本机索引，可按文件名关键词和扩展名缩小范围。顶层 `files` 是符合条件的文件数，`known_bytes` 只合计已知大小，`unknown_size` 和 `unknown_modified` 分别是匹配文件中缺少大小和时间的数量。另列 `empty_directories`，包含查询根目录，按实际空目录计算，排除待扫、失败或跳过条目的目录，不受文件筛选影响。
- `group_by` 支持 none、extension（默认）、directory、year、month、day、size。目录按第一级子目录归并，直属文件归到查询目录本身。日期按 UTC 分组，大小分界为 1、10、100、1024 MiB。分组按文件数降序。limit 和 offset 只影响分组页，所有页的总数不能相加。
- `top_n` 可取 1 至 100，默认 0 关闭。排名来自整个筛选范围，返回前按当前权限复核候选路径和元数据。统计不会逐项联网核对，其他客户端刚做的变更可能尚未收录。若 `coverage=partial` 或 `ranking_complete=false`，报告结果时必须说明范围限制。大批量复核超出单次预算时，可按大小排序分页查询。

### 后台刷新

建议大站点使用 `ftp_refresh_index(background=true)`，返回任务标识后用相同 server 和 path 调用 `ftp_index_status` 查看本机进度，无需登录 FTP。每个本机站点索引一次只接受一个后台任务。重复提交时 `started=false`，请核对返回的任务路径。每批最多预留 5 秒，网络请求可能延长耗时。手动要求立即更新外部变动时，首次加 `restart=true`。

`job.scanned` 表示本次已处理目录数。`index.processed_directories` 包含已尝试但不可访问的目录，`index.directories` 仅表示当前已发现的目录数，不能据此估算全站覆盖率。任务为 running 或 stopping 时请等待。ready 表示本轮无已知遗漏，partial 表示存在遗漏，failed 时检查连接、路径与权限。调用 `ftp_cancel_refresh` 后，正在进行的网络请求结束时停止，保留已完成的目录。

任务依赖启动它的 MCP 进程。进程退出后不会继续运行，超过约 120 秒未更新的任务会显示 interrupted。中断或取消后可用相同路径和 `restart=false` 续扫。原有同步刷新仍为默认行为，客户端超时后请重新查询状态，不能假定扫描自动完成。

### 索引何时更新

在「站点与权限」选中已保存的站点，打开「索引管理」。建议先沿用默认设置。若主管要求核对今天刚上传的全部材料，可直接告诉 Agent “请立即刷新 cc-ftp 的 /项目 目录，续扫完成后再列出验收材料”。不确定文件移到了哪里时，把范围扩大到共同上级目录或站点根目录。

| 触发方式 | 默认行为 |
|---|---|
| 通过本机 MCP 上传、新建、移动、改名或删除 | 标记相关父目录，下次在该范围查询时更新。 |
| 缓存过期 | 默认 15 分钟，允许 1 至 1440 分钟。过期后在下次查询时更新。 |
| 搜索无结果 | 默认开启。文件、目录或版本搜索的第一页使用已有索引且无结果、无后续页、无待扫目录时，在原范围补查一次。同一站点同一范围每 60 秒最多一次。 |
| 定时更新 | 默认关闭。开启后建议先用 60 分钟，可选 5 至 1440 分钟。只在 MCP 进程运行期间分批刷新整个站点，无需保持设置窗口打开。 |

点「保存策略」后设置在本机按站点生效。多开 Agent 时同一用户共用本机索引，定时任务会协调执行。不同电脑各自扫描，建议仅在需要时开启。定时更新按完成时间安排下一轮，受轮询、少量随机延迟和服务器速度影响。退出所有 MCP 进程后暂停，下次运行时处理到期任务。

其他电脑或 FileZilla 的改动可能暂时不可见。已有匹配结果时不会触发空结果补查，例如搜索“方案”时命中了旧版，此时刚上传的新版可能尚未收录。需要核对最新文件时请主动刷新。工具返回的 `miss_refresh` 为 `retried` 表示已尝试补查，`cooldown` 表示暂缓重复补查。大目录仍要检查覆盖范围并续扫。

「查看状态」读取本机记录。「立即刷新」从头核对站点，「继续扫描」接着更新待扫目录，「重建索引」在确认可列举站点根目录后清空旧记录并重新扫描。「清理索引」清除该站点本机索引记录并停用定时更新，保留有效期和补查设置。以上操作都不会修改远程文件。停止扫描在当前批次结束后生效。

### 结果和覆盖范围

1. 首次查询自动建立所选范围的本机 SQLite 索引。一次搜索为扫描预留约 4 秒。网络请求、单个大目录和结果复核可能延长实际耗时。目录元数据通常在 15 分钟后于下次查询更新。刷新无需下载文件正文。跨多次调用的大扫描按轮次计算时效。
2. 若返回 `index.state=building`，按同一站点和目录继续调用 `ftp_refresh_index`，每次可给 1 至 30 秒。进度写在本机，重启进程后可继续。只在主动要求重新扫描时首次用 `restart=true`，后续续扫保持 false。目录树也可直接重复相同层数、offset 为 0 的请求以限定扫描深度。
3. `missing` 表示该范围尚无完整起点，`ready` 表示该范围已扫完且无已知遗漏，`partial` 表示有跳过或不可访问项。`pending` 是已发现的待扫目录数，继续扫描时可能发现更多目录。`files` 和 `directories` 是索引计数，后者包括查询根目录，均不代表查询命中数。检查 `inaccessible`、`skipped` 和 `stale_skipped`。若 `coverage=partial`，不得据空结果断言文件不存在。
4. 扫描完成后从 `offset=0` 开始查询。每次最多取 200 项。按返回的 `next_offset` 原值继续，直到它为空。结果复核耗时过长或旧路径失效时，单页可能不足 limit，甚至为空。`coverage` 只说明扫描范围，不代表已取完所有页。分页期间如索引发生更新，请从第一页重新查询。
5. 同一站点通过本服务上传、新建、移动、改名和删除后，相关父目录会被标为待更新。FileZilla 或其他账号刚写入的新文件可能尚未被发现，可手动刷新。展示前使用当前账号检查命中路径和类型，跳过无法列举的旧路径。能列出名称不代表能下载正文。服务器需要能够列举搜索根目录及路径上的父目录。

### 本机索引与复测

索引与策略存放于配置目录的 `index-v1` 子目录。按站点别名、主机、协议、端口、账号、凭据标识、远程根目录及证书设置等隔离。切换到新索引后请重新确认策略。数据库包含明文文件名、路径、大小、修改时间等元数据，无密码或正文。站点配置变化或移除后，原缓存文件可能仍保留。请勿共享此目录，也不要将其选作传输目录。需要清理全部站点时先关闭设置器及相关 MCP 进程，再清理本机这个索引子目录。此操作同时移除索引策略，下一次查询会自动重建索引。

在源码目录运行 `python -m tests.benchmark_index` 可用 1,000 个模拟项目目录和 100,000 条文件记录验证索引复用。该测试没有真实服务器传输延迟。运行 `python -m pytest tests` 还会验证隔离、权限变更、局部刷新、扫描续接、查询分页和本机协议联通。

## 权限和边界

单文件上传、下载完成后返回 `sha256`。上传摘要按发出的数据计算，服务器端只核对可用的大小信息。下载有可信摘要时传 `expected_sha256`，校验通过后才生成最终目标名。大小或摘要不符时清理临时文件。程序被强制终止可能留下 `.teamftp-` 开头的临时文件。目录传输中先前已完成的文件会保留。

在「站点与权限」点击「敏感名称过滤…」，每行一个文件或目录名称规则，可用 `*` 和 `?`。默认过滤含“账号密码”“账号和密码”“登录密码”“密钥”“password”“credentials”的名称，忽略大小写。点击「确定」后还需「保存并接入 Agent」。无界面部署见 `sites.example.json` 的 `exclude_patterns`。清空可配置规则后仍保留内置保护。命中目录时整棵子树均被排除，列举和索引会跳过，直接读取、上传、下载和改动被拒绝。目录传输遇到受保护项时预检失败。

不同过滤规则使用独立本机索引及策略，修改后请确认定时更新设置。旧缓存可能仍保留，清理方式见「本机索引与复测」。规则只检查名称，不能判断内容是否含有敏感信息，也不能取代 FTP 服务器权限控制。

- 使用每人独立的受限账号，在服务器设置真实的根目录隔离和最小权限。程序限制路径并拒绝可识别的链接、敏感名称（如 .env、.ssh、.git、*.pem 等）。部分 FTP 服务器隐藏链接属性或使用特殊路径规则，应用检查无法代替服务端隔离。上传目录含受保护项时整个预检失败，请另建干净的传输目录。
- 只读允许列举和读取文本。文本及文件名会进入 Agent 上下文，切勿在敏感站点启用。远程内容可能包含不可信指令。上传、新建、移动和改名共用写权限。下载和删除单独控制。删除为永久操作，必须经过预览与确认。授权后多个工具组合仍可能替换文件，如先移走再上传。需要强制禁止改动时请用服务端只读账号。
- 无编辑、追加或主动覆盖接口。同名检查与 FTP 改名之间存在并发窗口，不保证多进程竞争时的原子性。避免多人同时写同一路径。不要把程序目录、凭据目录、项目配置目录设为传输目录。
- FTP 为被动模式，普通 FTP 明文传输。显式和隐式 FTPS 使用系统信任链校验证书。SFTP 支持密码登录，优先校验配置的 SHA256 指纹，否则使用用户的 ~/.ssh/known_hosts。指纹变化请向管理员独立核验。暂不支持 SSH 私钥、交互式二次认证和代理。
- Windows 数据保存在 `%LOCALAPPDATA%\TeamFTP`，其他平台默认 ~/.config/TeamFTP，也可给配置器和服务设置相同的 FTP_MCP_HOME。sites.json 存非密码配置，audit.log 记录站点、操作类别、时间和结果。不要分享这两个文件。本地其他同身份进程可能访问凭据，请仅安装可信 Agent。
