# devdoctor

`devdoctor` 是一个**只读**的开发者环境健康检查工具：扫描目录占用、找出构建/缓存目录和大文件，并检查 `PATH` 里的重复项与不存在项。它只依赖 Python 标准库，结果确定、可脚本化，适合在杂乱的开发机上快速得到可靠数字。

v2 新增 **`devdoctor ui` 本地网页界面（体检报告单风格）** 和可选的 **在线 LLM「体检医生」**：在设置里填写 OpenAI 兼容接口后，可以请医生根据脱敏元数据生成结构化诊断，并对单个条目追问「这是什么？」。没有配置 LLM 时，全部核心体检功能仍可离线使用。

> **安全提示：`devdoctor` 不会删除、移动或修改任何被扫描的文件，也不会修改 `PATH`。**
> `scan` 只有在显式传入 `--report FILE.md` 时才会写入指定的报告文件（必要时创建其父目录）；`ui` 的 LLM 设置只保存在 `~/.devdoctor/config.json`。除此之外不产生任何写入。所有“建议”都只是信息提示。

## 功能

- **`scan <path>`**：递归统计总大小、文件/目录数量；列出最大的 N 个目录（递归聚合大小）和最大的 N 个文件；识别常见构建/缓存目录并按大小排序；列出超过阈值的大文件。
- **`path`**：检查 `PATH` 中不存在的条目和重复条目（Windows 下大小写不敏感），打印汇总与明细。
- **`ui`（v2）**：启动仅监听 `127.0.0.1` 的本地网页界面，可视化展示总览、大目录、缓存、大文件、PATH 与体检报告；支持后台扫描进度、刷新恢复最近一次结果。
- **在线体检医生（v2，可选）**：兼容 OpenAI `chat/completions` 接口，生成「总评 + 按风险分级的处置建议 + 先别动清单 + 习惯建议」，并支持对单个条目点「这是什么？」获取中文解释。只发送脱敏元数据，详见下文。
- **`--json`**：把同样的数据以 JSON 输出到标准输出，方便后续脚本或 LLM 消费。
- **`--report FILE.md`**：额外写出 Markdown 报告，方便贴给协作者或 agent。
- **安全遍历**：不跟随符号链接（symlink）和 Windows 目录联接（junction），不会因循环而卡死或逃出扫描目录；不可读条目会被跳过并计入 `skipped`；支持 Windows 长路径（`\\?\` 前缀）。
- **零运行时依赖**：仅使用 Python 标准库；`scan` / `path` 不发起任何网络请求，不需要 API key。

## 安装

需要 **Python >= 3.11**。运行时只使用标准库；`pytest` 和 `ruff` 是开发依赖。

推荐先在项目目录创建独立的虚拟环境（`.venv/` 已写入 `.gitignore`），再在虚拟环境里用 `python -m pip` 安装，避免 `pip` 指向其他 Python 版本：

Windows（PowerShell）：

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

macOS / Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

安装后可以直接运行，或激活虚拟环境后运行：

```powershell
.\.venv\Scripts\devdoctor.exe path
# 或使用虚拟环境里的 Python 模块入口
.\.venv\Scripts\python -m devdoctor path
# 或先激活虚拟环境（PowerShell: .\.venv\Scripts\Activate.ps1；macOS/Linux: source .venv/bin/activate）
devdoctor path
```

只安装运行所需部分可用 `.\.venv\Scripts\python -m pip install -e .`（macOS / Linux 为 `python -m pip install -e .`）。

> **Windows 提示**：直接运行裸 `pip` 可能属于另一个 Python 安装（例如旧版 Python 3.8），而不是 `python` 指向的 3.11。建议始终使用 `.\.venv\Scripts\python -m pip`（激活虚拟环境后可用 `python -m pip`）。

### 故障排查

- `ERROR: Package 'devdoctor' requires a different Python: ... not in '>=3.11'`：使用的 `pip` 来自较旧的 Python 安装。请改用 `.\.venv\Scripts\python -m pip` 安装，并检查 `python --version` 与 `where.exe pip` 确认 `python` 和 `pip` 的来源。
- 安装时报 `No matching distribution found for setuptools>=...`：通常是镜像源缓存过旧。本项目构建要求为 `setuptools>=61`，可更新镜像缓存后重试，或临时指定官方源 / 其他镜像，例如 `.\.venv\Scripts\python -m pip install -e ".[dev]" --index-url https://pypi.org/simple`。

## 使用

```text
devdoctor scan [PATH] [--top N] [--large-mb N] [--json] [--report FILE.md]
devdoctor path [--json] [--report FILE.md]
devdoctor ui [--port N] [--no-open]
```

### `scan`

```text
devdoctor scan [PATH] [--top N] [--large-mb N] [--json] [--report FILE.md]
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `PATH` | `.` | 要扫描的目录。扫描根目录本身必须是真实目录；如果它是符号链接/目录联接会被拒绝。 |
| `--top N` | `10` | 显示最大的 N 个目录和 N 个文件。必须是非负整数。 |
| `--large-mb N` | `100` | 大文件阈值，单位 MB（按 1 MB = 1024 × 1024 字节换算，`>=` 即列入）。必须是非负数。 |
| `--json` | 关闭 | 在标准输出打印 JSON，而不是文本表格。 |
| `--report FILE.md` | 不写文件 | 额外写入 Markdown 报告。与 `--json` 同时使用时，标准输出仍是 JSON，报告仍是 Markdown。 |

`scan` 返回的数据口径：

- `total_bytes`：所有被统计的普通文件的逻辑大小之和（`st_size`）。符号链接/目录联接和被跳过的不可读内容不计入。
- `total_files`：普通文件数量。
- `total_dirs`：扫描根目录下的子目录数量（不含根目录自身）；不可读的目录也会计入目录数，同时计入 `skipped`。
- `skipped`：被跳过条目总数，等于 `skipped_links`（符号链接与 Windows 目录联接）+ `skipped_errors`（读取失败的目录/条目、stat 失败，以及 socket/FIFO/设备等非普通文件项）。
- `largest_dirs`：按递归聚合大小排序的前 N 个目录，**不包含扫描根目录自身**；嵌套目录各自独立列出，因此表格中的“占比”相加可能超过 100%。
- `largest_files`：按大小排序的前 N 个文件。
- `cache_dirs`：目录名（basename，任意深度）命中以下任一名称的目录，按其完整递归大小从大到小排列：`.venv`、`venv`、`node_modules`、`__pycache__`、`.pytest_cache`、`.mypy_cache`、`.ruff_cache`、`.cache`、`node_cache`、`dist`、`build`、`target`。不会因为命中缓存名就停止遍历其内部。
- `large_files`：所有大小 `>= large_threshold_bytes` 的文件，按大小从大到小排列；“散落大文件”并不是排除缓存目录后的结果，缓存目录里的文件只要达到阈值同样会列出。
- 所有相对路径统一使用 `/` 分隔，方便在不同平台间复制；`root` 是绝对路径，且不会解析其中的符号链接。

退出码：`0` 表示成功；`2` 表示参数错误、扫描路径不可用或报告写入失败。

### `path`

```text
devdoctor path [--json] [--report FILE.md]
```

`path` 只读取当前进程的 `PATH` 环境变量并检查磁盘上是否存在对应路径，不会修改 `PATH`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--json` | 关闭 | 在标准输出打印 JSON。 |
| `--report FILE.md` | 不写文件 | 额外写入 Markdown 报告。 |

口径说明：

- 列表分隔符跟随当前平台：Windows 用 `;`，POSIX 用 `:`。条目可以使用 `\` 或 `/` 作为目录分隔符。
- 重复判断先规范化路径（合并重复分隔符、去掉末尾斜杠和 `.` 等），Windows 下再做大小写不敏感比较；**不解析符号链接**，因此指向同一目录的不同链接不会被判为重复。
- 空条目（例如开头、结尾或连续的分隔符）按“当前目录”处理并保留。
- 存在性使用 `os.path.exists`（文件或目录都算存在），只检查存在与否，不检查可执行权限或条目顺序。
- `duplicate_entries` 是冗余出现次数（`总条目数 - 去重后条目数`）；例如同一条目出现 3 次记为 2 条重复、1 组重复。
- `entries` 中每个条目包含原始 `path`、规范化后的 `normalized`、`exists`、`duplicate`，以及重复项首次出现的序号 `duplicate_of`。

退出码：`0` 表示成功；`2` 表示参数错误或报告写入失败。

### 图形界面（v2）

```text
devdoctor ui [--port N] [--no-open]
```

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `--port N` | `0` | 监听端口。`0` 表示由系统自动选择空闲端口，避免端口冲突。 |
| `--no-open` | 关闭 | 启动后不自动调用默认浏览器（适合测试或远程/无桌面环境）。 |

启动后终端会打印地址，例如：

```text
devdoctor 界面已启动：http://127.0.0.1:54321
按 Ctrl+C 退出
```

默认会自动打开浏览器；按 `Ctrl+C` 结束服务并释放端口。服务**只绑定 `127.0.0.1`**，不监听公网地址、没有登录鉴权，属于单人本机工具。

界面（中文，单页「体检报告单」风格）能做什么：

- 顶部输入扫描路径（默认 `~`，点击「开始体检」后后台扫描并显示当前路径、已统计文件数等进度）。
- **总览**：总体积、文件/目录数、缓存合计及占比、大文件、PATH 失效/重复等检验指标，以及 Top 5 大目录分布。
- **大目录 / 缓存 / 大文件**：表格展示路径、大小、最近修改时间；配置了 LLM 后每行有「这是什么？」按钮，可就地展开医生的中文解释。
- **PATH**：列出不存在的条目和重复条目；v2 只提示，不修改 `PATH`（该页不提供追问按钮）。
- **医生意见**：一键诊断生成总评、处置建议（安全/谨慎分级，安全在前）、先别动清单和生活习惯建议；诊断结果只保存在当前页面内存中，刷新后需要重新诊断。
- 刷新页面会通过 `/api/result` 恢复最近一次扫描结果（仅保存在服务进程内存里，重启进程后清空）。
- 全程只读：不删除、不移动、不修改任何被扫描文件，不执行任何清理命令；清理/整理功能留到后续版本。

#### 配置在线体检医生

体检医生使用 **OpenAI 兼容接口**（`POST {base_url}/chat/completions`）。在页面右上角「设置」中填写三项：

- **API 地址（base_url）**：通常以 `/v1` 结尾。
  - DeepSeek 示例：`https://api.deepseek.com/v1`，模型 `deepseek-chat`
  - OpenAI 示例：`https://api.openai.com/v1`，模型 `gpt-4o-mini`
- **模型（model）**：不能为空。
- **API Key**：密码框输入；已保存时不会回显明文，留空表示不修改，也可勾选「清除已保存的 Key」。

Key 只保存在本机 `~/.devdoctor/config.json`（Windows 为 `C:\Users\<用户名>\.devdoctor\config.json`，尽力设为仅当前用户可读），只由本地后端在请求你配置的 LLM 端点时使用，不会回显到页面、不会写进日志、不会进入 URL。

也支持环境变量覆盖（**优先级高于界面/配置文件中的值**）：

| 环境变量 | 作用 |
| --- | --- |
| `DEVDOCTOR_LLM_BASE_URL` | 覆盖 API 地址 |
| `DEVDOCTOR_LLM_MODEL` | 覆盖模型名 |
| `DEVDOCTOR_LLM_API_KEY` | 覆盖 API Key |
| `DEVDOCTOR_CONFIG_DIR` | 改变配置文件目录（默认 `~/.devdoctor`，便于测试或便携使用） |

注意：环境变量存在时以环境变量为准；此时在界面里修改或清空 Key 只改配置文件，环境变量覆盖仍然生效。

#### 隐私说明

- 发给 LLM 的**只有脱敏元数据**：扫描根路径、总大小/文件数/目录数/跳过数、最多 15 条大目录、20 条缓存目录、15 条最大文件、15 条大文件摘要，以及 PATH 统计与最多 10 条失效项。家目录前缀会替换为 `~`，长字符串会截断，整体摘要控制在约 8 KB 内。
- **绝不读取或发送文件内容**，不发送环境变量值（只发送 PATH 条目的路径字符串和是否存在/重复），不把 API Key 发给除你配置的 LLM 端点以外的任何服务。
- 本地 `/api/*` 响应保留真实绝对路径，仅用于界面展示、复制和作为「这是什么？」请求参数；本地界面不引用任何外部 CDN、字体或图片，离线也能使用核心体检功能。
- 未配置 LLM 时，界面不显示「这是什么？」和诊断入口，所有扫描功能照常可用。

#### 常见错误排查

| 提示 | 可能原因与处理 |
| --- | --- |
| 还没有配置在线 LLM… | 在「设置」里填写 API 地址、Key 和模型后保存。 |
| API Key 无效或权限不足 | Key 填错、已撤销或额度权限不足；检查 Key 与模型权限。 |
| 接口地址可能不对…（HTTP 404） | `base_url` 通常需要以 `/v1` 结尾，或路径写错。 |
| 请求太频繁或额度不足（HTTP 429） | 稍后重试，或检查账户余额/限流。 |
| 医生回复超时 | 检查网络或代理；诊断超时 60 秒，追问 30 秒，只尝试一次。 |
| 无法连接 LLM 服务 | 检查网络、代理、防火墙，或本地端点（如 Ollama 的 OpenAI 兼容地址）是否已启动。 |
| 医生回复格式异常，请重试 | 模型没有按要求返回 JSON 诊断；重试或换一个模型。 |
| 无法连接本地服务，请确认 devdoctor ui 仍在运行 | 本地 `ui` 进程已退出或终端被关闭；重新运行 `devdoctor ui`。 |

## 真实示例输出

以下输出均来自本机实际运行（`devdoctor 0.1.0`，Python 3.11）。数字会随目录内容和 `PATH` 变化。

### `scan` 示例

在一个临时示例目录上运行：里面有两个项目、缓存目录、一个 `.venv` 和几个大文件。

```powershell
devdoctor scan C:\Users\31706\AppData\Local\Temp\opencode\devdoctor-demo --top 4 --large-mb 30
```

```text
devdoctor scan 扫描结果
根目录：C:\Users\31706\AppData\Local\Temp\opencode\devdoctor-demo
总大小：183.01 MB（191897600 字节）
文件：9    目录：17    跳过：0

最大目录 (Top 4)
    大小   占比  路径
--------  -----  ---------------------------
97.01 MB  53.0%  projects
64.00 MB  35.0%  projects/alpha
62.00 MB  33.9%  old-backups
38.00 MB  20.8%  projects/alpha/node_modules

最大文件 (Top 4)
    大小  路径
--------  ---------------------------------------------------------
62.00 MB  old-backups/disk-image.iso
38.00 MB  projects/alpha/node_modules/left-pad.js
26.00 MB  projects/alpha/.venv/lib/python3.11/site-packages/pkg.bin
24.00 MB  downloads/archive.zip

构建/缓存目录（按大小排序）
    大小  名称           路径
--------  -------------  ---------------------------
38.00 MB  node_modules   projects/alpha/node_modules
26.00 MB  .venv          projects/alpha/.venv
21.00 MB  build          projects/beta/build
12.00 MB  dist           projects/beta/dist
 4.00 KB  .pytest_cache  projects/beta/.pytest_cache

大文件 (>= 30.00 MB)
    大小  路径
--------  ---------------------------------------
62.00 MB  old-backups/disk-image.iso
38.00 MB  projects/alpha/node_modules/left-pad.js

建议（仅供参考；devdoctor 是只读工具，不会删除或修改任何文件）
- 发现 5 个构建/缓存目录，合计 97.00 MB；可优先人工确认：projects/alpha/node_modules (38.00 MB)、projects/alpha/.venv (26.00 MB)、projects/beta/build (21.00 MB)。
- 发现 2 个大文件，合计 100.00 MB；最大的是 old-backups/disk-image.iso (62.00 MB)，建议确认是否仍需要保留。
- 如确需清理，请先核对路径，再使用对应项目推荐的清理方式或手动处理。
```

### `path` 示例

下面在 PowerShell 中临时替换当前进程的 `PATH` 来演示重复项和不存在项（不会改动系统或用户环境变量）：

```powershell
$env:PATH = 'C:\Windows\System32;C:\Windows;C:\missing\bin;c:\windows\system32'
devdoctor path
```

```text
devdoctor path 检查结果
分隔符：;    大小写：不敏感
条目总数：4    存在：3    不存在：1    重复条目：1 条（1 组）

不存在的条目 (1)
#  路径
-  --------------
3  C:\missing\bin

重复条目 (1 组)
次数  出现序号  路径
----  --------  -------------------
   2  #1, #4    C:\Windows\System32

提示：空条目表示当前目录；PATH 检查只读取环境变量和判断路径是否存在，不会修改 PATH。
```

### JSON 与 Markdown

```powershell
devdoctor scan . --top 10 --large-mb 100 --json
devdoctor scan . --report scan-report.md
devdoctor path --json
devdoctor path --report path-report.md
```

- `scan --json` 顶层字段：`root`、`total_bytes`、`total_files`、`total_dirs`、`skipped`、`skipped_links`、`skipped_errors`、`top`、`large_threshold_bytes`、`largest_dirs`、`largest_files`、`cache_dirs`、`large_files`。v2 在每个 `largest_dirs` / `largest_files` / `cache_dirs` / `large_files` 条目中新增 `modified_ts` 字段（epoch 秒，取不到时为 `null`）：文件条目取自身 mtime，目录条目取子树内文件的最新 mtime（空目录退回目录自身 mtime），供网页界面显示相对时间和 LLM 摘要使用。既有字段、文本输出和 Markdown 报告不变。
- `path --json` 顶层字段：`separator`、`case_insensitive`、`total_entries`、`existing_entries`、`missing_entries`、`duplicate_entries`、`duplicate_groups`、`entries`。

标准输出统一使用 UTF-8 和 LF 换行，`--report` 写出的 Markdown 同样是 UTF-8 + LF。在旧版 Windows PowerShell 5.1 中直接把子进程输出接入管道（如 `| Tee-Object`）时，PowerShell 可能按系统 ANSI 代码页解码 UTF-8 中文；可先执行 `chcp 65001` 并设置 `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8`，或者直接使用 `--report` / `--json` 落盘。

## 模块划分（v2）

代码继续按“数据采集与渲染分离”组织，`scan` / `path` 命令行路径本身仍然确定且只读：

- `devdoctor/scan.py`：只读目录扫描、递归大小聚合、缓存目录与大文件识别；v2 增加 `modified_ts` 与可选进度回调。
- `devdoctor/pathenv.py`：检查 `PATH` 并返回 `PathInspection` 数据类。
- `devdoctor/render.py`：把数据类渲染为文本、Markdown 或 JSON。
- `devdoctor/cli.py`：argparse 入口、报告写出、退出码，以及 `ui` 子命令。
- `devdoctor/llm.py`：本地配置读写（`~/.devdoctor/config.json` 与环境变量覆盖）、OpenAI 兼容客户端、脱敏摘要构造、提示词与模型输出容错解析。
- `devdoctor/server.py`：仅监听 `127.0.0.1` 的 `ThreadingHTTPServer`、静态资源白名单、后台单任务扫描、同源 JSON API 与错误映射。
- `devdoctor/web/`：随包分发的 `index.html`、`style.css`、`app.js`（原生 HTML/CSS/JS，无外部 CDN/字体/图片）；动态 DOM 全部使用 `textContent` 构建。

## 项目结构

```text
devdoctor/
  __init__.py     版本号
  __main__.py     支持 python -m devdoctor
  cli.py          argparse 入口、报告写出、退出码、ui 子命令
  scan.py         只读目录扫描、递归大小聚合、缓存目录与大文件识别、modified_ts、进度回调
  pathenv.py      PATH 解析、规范化、存在性与重复检查
  render.py       文本表格、Markdown 报告、JSON 渲染
  llm.py          配置读写、OpenAI 兼容客户端、脱敏摘要、体检医生提示词与输出解析
  server.py       本地回环 HTTP 服务、扫描任务管理、JSON API
  web/
    index.html    单页界面结构（体检报告单）
    style.css     报告单主题样式（无外部资源）
    app.js        前端逻辑（仅调用本地 /api/*，textContent 渲染）
tests/
  test_scan.py       扫描、缓存目录、阈值、链接/联接、权限、长路径、只读性、mtime、进度
  test_pathenv.py    PATH 重复/缺失、Windows 与 POSIX 规则、空条目
  test_render.py     表格对齐、文本/Markdown/JSON 渲染
  test_cli.py        子进程 CLI 冒烟、退出码、报告、入口点
  test_cli_ui.py     ui 子命令参数、启动/退出、绑定失败、旧命令回归
  test_llm.py        配置读写、环境变量覆盖、客户端错误映射、脱敏摘要、输出解析
  test_server.py     静态资源、扫描任务生命周期、路径穿越防护、请求体上限
  test_server_llm.py 配置/诊断/追问 API 路由、桩 LLM 端到端、错误映射
  test_web_ui.py     静态页面结构、无外部资源、无 HTML 注入汇、JS 语法冒烟
docs/superpowers/    v2 设计稿与实施计划
.github/workflows/ci.yml
pyproject.toml
```

## 安全说明

- **只读**：`scan` 和网页体检只读取目录项和文件元数据（`scandir` / `lstat`），不打开、不读取、不写入、不删除、不重命名被扫描的文件。`ui` 与体检医生不执行任何清理、删除、移动或修改 `PATH` 的操作。
- **不跟随链接**：符号链接和 Windows 目录联接（junction）不会被进入，也不会被计入大小；如果扫描根目录本身是符号链接/目录联接，会直接报错退出。`path` 只对条目做存在性检查，不会进入目录。
- **跳过不可读项**：权限不足、被占用、无权限访问等读取失败不会中断整个扫描，会计入 `skipped`。但扫描根目录本身无法访问或不是目录时会报错退出。
- **写入范围**：显式传入 `--report FILE.md` 时写入该报告（并创建缺失的父目录）；`devdoctor ui` 的 LLM 设置写入 `~/.devdoctor/config.json`（或 `DEVDOCTOR_CONFIG_DIR` 指定目录）。除此之外不写入任何被扫描文件或系统配置。
- **建议不是命令**：输出中的“建议”和医生诊断只是信息提示，不包含、也不会执行任何删除操作。
- **本地服务与网络**：`devdoctor ui` 只绑定 `127.0.0.1`，静态资源白名单仅 `index.html` / `app.js` / `style.css`，请求体上限 64 KB；接口不做跨域。`scan` / `path` 不发起网络请求；只有当你配置了 LLM 并点击诊断/追问时，本地后端才会向你配置的 OpenAI 兼容端点发送脱敏元数据。
- **密钥保护**：API Key 只由本地后端读取，`GET /api/config` 只返回 `has_api_key`，不写日志、不进 URL、不回显到页面；异常文本不包含 Key。配置文件写入使用临时文件 + 原子替换，并尽力设置仅当前用户可读权限。

## 已知限制

- 报告的是文件逻辑大小（`st_size`），不是磁盘实际分配空间；稀疏文件、NTFS 压缩、云占位文件等场景下可能和资源管理器显示的“占用空间”不同。
- 硬链接按目录项分别计入，同一份数据可能被统计多次。
- 被跳过的符号链接/目录联接只计数，不统计其大小。
- 缓存目录按目录名识别，`build`、`dist`、`target` 这类通用名称可能误判；嵌套缓存目录的大小会重复出现在各自条目中。
- 最大目录列表包含相互嵌套的目录，百分比之和可能超过 100%，且不含扫描根目录自身。
- 不可读目录的内容未知，其大小按 0 处理且不会出现在“最大目录”和“缓存目录”列表中，但会计入目录数和 `skipped`。
- `PATH` 检查只判断路径是否存在，不验证是否可执行、顺序是否合理，也不展开 `%VAR%` 或 `~`；重复判断基于规范化字符串，不解析符号链接或 Windows 8.3 短路径。
- 没有提升权限、没有清理/修复功能，也不适合作为整块磁盘的磁盘占用分析器。
- v2 界面是浏览器打开的本地网页，不是独立桌面窗口；每次只允许一个扫描任务；诊断结果不持久化、刷新后需重新诊断；LLM 调用为一次性 JSON 响应（非流式），单次失败不自动重试；诊断超时约 60 秒、单条追问超时约 30 秒。清理/整理动作留到后续版本。
- 在线体检医生的效果取决于所配置模型对 JSON 输出的遵循程度；本地模型需要提供 OpenAI 兼容的 `/chat/completions` 接口。
- 极端文件名（例如无法按 UTF-8 解码的字节、Windows 孤立代理字符）在文本/JSON 编码输出时可能被替换为 `?` 或 U+FFFD 等替代字符，此时输出中的路径字符串不再逐字节可逆；文件计数和大小统计不受影响。
- CI 覆盖 Python 3.11 和 3.12（Windows 与 Ubuntu）；其他版本未验证。

## 开发与测试

```powershell
python -m pip install -e ".[dev]"
ruff check .
pytest -q
```

`pyproject.toml` 中配置了 `pythonpath = ["."]`，因此即使在只安装了 `pytest` 和 `ruff`、尚未安装 `devdoctor` 的干净环境里，直接运行 `pytest -q` 也能导入当前源码并通过；两个依赖已安装 console script 的测试（`test_console_script_entry_point_is_registered`、`test_console_script_executable_help`）在未安装包时会自动 `skip`，执行 `pip install -e ".[dev]"` 后则会实际校验入口点。v2 测试全部使用临时 `DEVDOCTOR_CONFIG_DIR` 与本地 `127.0.0.1` 桩服务，不访问真实网络、不读写真实用户配置目录。

CI（`.github/workflows/ci.yml`）在推送到 `main` 和针对 `main` 的 Pull Request 上运行，矩阵为 `windows-latest` / `ubuntu-latest` × Python `3.11` / `3.12`，步骤为安装 `-e ".[dev]"`、`ruff check .` 和 `pytest -q`。

## License

MIT，见 [LICENSE](LICENSE)。
