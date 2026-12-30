# devdoctor v2 设计稿：本地 Web 界面 + 在线 LLM「体检医生」

- 日期：2026-12-30
- 状态：待主人确认（确认后提交到仓库 `docs/superpowers/specs/2026-12-30-v2-ui-llm-design.md`）
- 基线：`orca-practice` 仓库 `main`（v1 已合并：`devdoctor` CLI，只读体检）

## 1. 意图与为什么

v1 是只读的命令行体检工具（`devdoctor scan <路径>`、`devdoctor path`），给出数字和列表，但主人觉得在命令行里看和用都麻烦。v2 要做两件事：

1. **一个能打开的图形界面**：`devdoctor ui` 启动后自动在浏览器打开本地页面，可视化展示体检结果。
2. **接入在线 LLM，人设为「体检医生」**：扫描后由医生给出“总评 + 按风险分级的处理建议 + 别动清单”，并支持对单个条目点「这是什么？」追问。

清理/删除/移动等“能操作、能清理”的能力**明确留到后续版本**；v2 全程保持只读。

## 2. 目标与非目标

### 目标
- `devdoctor ui` 一条命令打开本地 Web 界面（仅监听 `127.0.0.1`），保留现有 `scan` / `path` CLI 不变。
- 界面提供：路径输入 + 开始体检、后台扫描与进度、总览、大目录、缓存、大文件、PATH、体检报告、设置。
- 「体检医生」：在线 OpenAI 兼容 API（`base_url` + `api_key` + `model`），界面内配置；可一键诊断，也可对单个条目追问「这是什么？」。
- 隐私：只发送**元数据**（路径/名称、大小、时间、计数、风险项），家目录路径替换为 `~`；**绝不读取或发送文件内容**，不发送环境变量值、不发送 API Key 到第三方（只发给用户配置的 LLM 端点）。
- 没配 LLM 时核心体检功能完整可用，诊断入口隐藏或提示去配置。
- 无新增运行时第三方依赖（继续 stdlib-only）；测试不访问真实网络。

### 非目标（v2 不做）
- 删除、移动、清理、改 PATH 等任何写操作；执行命令。
- 独立桌面窗口 / 安装包 `.exe`（后续可用 pywebview/Tauri 包壳）。
- 多用户、远程访问、登录鉴权、公网部署。
- 诊断历史持久化、定时扫描、自动刷新。
- 本地模型专用适配（OpenAI 兼容的本地端点如 Ollama 自然可用，但不做专门适配）。
- 英文界面 / 多语言。

### 成功标准
- 新用户在 Windows PowerShell 按 README 建好 venv 后，`devdoctor ui` 自动打开页面；在界面上点「开始体检」能看到进度和完整结果。
- 在设置里填入 API 地址/Key/模型后，点「请医生诊断」能在合理时间（约 15 秒内）得到结构化的中文诊断；点任意条目的「这是什么？」能展开一段可读解释。
- 断网/Key 错/超时都有清晰的中文错误提示，界面不崩。
- CI 4 个任务继续全绿（Windows + Ubuntu × Python 3.11/3.12），`ruff check .` 通过。

## 3. 约束

- Python >= 3.11；运行时只用标准库（`http.server`、`urllib.request`、`json`、`threading`、`webbrowser`、`pathlib` 等）；开发依赖继续是 `pytest` + `ruff`。
- 复用 v1 的扫描与 PATH 检查逻辑（`devdoctor/scan.py`、`devdoctor/pathenv.py`），不改变它们的既有输出行为。
- 界面文案中文为主；代码、注释、提交信息英文，和现有仓库一致。
- Windows 优先，同时兼容 macOS/Linux。
- 静态资源随包分发（放在包目录内的 `web/` 文件夹，运行时用 `importlib.resources` 或 `Path(__file__).parent` 定位）。
- 单人本机工具：服务只绑定回环地址，无鉴权（不监听 `0.0.0.0`）。

## 4. 已选方案与理由

| 决策 | 选择 | 被否方案与原因 |
|---|---|---|
| 界面形态 | **A. 本地 Web 界面**：stdlib HTTP 服务 + 单页原生 HTML/CSS/JS，浏览器打开 | B. 原生窗口（PySide6/pywebview）：引入重依赖、破坏 stdlib-only、开发翻倍；C. TUI：主人嫌命令行麻烦；Electron/Tauri：过重 |
| LLM 调用位置 | **Python 后端代理**：前端只调本地 `/api/*`，由后端 `urllib` 请求 LLM | 浏览器直连：暴露 API Key、CORS 问题 |
| 返回方式 | **一次性 JSON**（非流式），界面显示“医生正在看报告…” | SSE 流式：体验稍好但 v2 复杂度和测试成本明显更高，可后续再加 |
| LLM 接口 | **OpenAI 兼容** `POST {base_url}/chat/completions` | 各厂商专有 SDK：会引入依赖或适配负担 |
| 人设 | **体检医生**：冷静、分风险等级、只给建议 | 资深运维同事 / 整理收纳师 / 安静播报员（主人已选医生） |

## 5. 详细设计

### 5.1 命令与服务

`devdoctor ui [--port N] [--no-open]`
- 启动 `ThreadingHTTPServer`，默认绑定 `127.0.0.1`，端口默认 `0`（系统分配空闲端口，避免冲突）；`--port` 可固定。
- 启动后打印 URL（如 `devdoctor 界面已启动：http://127.0.0.1:54321`）；除非 `--no-open`，用 `webbrowser.open` 打开默认浏览器；`Ctrl+C` 优雅退出。
- 只负责本地服务；不自动开始扫描，页面打开后由用户点「开始体检」。

### 5.2 静态资源与接口

包内新增 `devdoctor/web/index.html`、`app.js`、`style.css`（不引用任何外部 CDN/字体，离线可用）。接口均为同源 JSON，请求体上限 64 KB：

| 方法 路径 | 作用 | 请求 / 响应要点 |
|---|---|---|
| `GET /` 及三个静态文件 | 提供界面 | 仅允许白名单文件，防目录穿越 |
| `POST /api/scan` | 启动一次扫描 | 请求 `{ "path": "C:\\..." }`（缺省为用户家目录）；返回 `{ "jobId": "..." }`；已有扫描在跑返回 409 |
| `GET /api/scan/<jobId>` | 查询进度/结果 | `{ "status": "running"\|"done"\|"error", "progress": {"files": n, "dirs": n, "bytes": n, "current": "路径"}, "result": {...}?, "error": "..."? }` |
| `GET /api/result` | 最近一次完成的扫描结果（页面刷新后恢复用） | 无则 `{ "result": null }` |
| `GET /api/path` | PATH 体检 | 直接返回现有 PATH 检查的数据 |
| `GET /api/config` | 读取 LLM 配置（**不返回明文 key**） | `{ "llm": { "base_url": "...", "model": "...", "has_api_key": true } }` |
| `PUT /api/config` | 保存 LLM 配置 | 请求 `{ "base_url", "model", "api_key"?: "...", "clear_api_key"?: false }`；`api_key` 缺省或空串表示“不修改已保存的 key”；校验 base_url 以 `http://` 或 `https://` 开头、model 非空 |
| `POST /api/diagnose` | 医生诊断 | 用最近一次扫描结果生成报告；返回 `{ "ok": true, "diagnosis": { ...见 5.4... } }` 或 `{ "ok": false, "error": {"code", "message"} }` |
| `POST /api/explain` | 单条目「这是什么？」 | 请求 `{ "name", "path", "kind": "dir"\|"cache"\|"file"\|"path_entry", "size_bytes"?, "modified_days"?, "extra"?: "..." }`；返回 `{ "ok": true, "explanation": "..." }` |

约定：
- 错误统一 `{ "ok": false, "error": { "code": "...", "message": "中文可读信息" } }`，同时给出合适的 HTTP 状态码（400 参数/未配置、401→映射 502 或 502 说明 key 无效、404 未知 job、409 扫描进行中、502 上游网络/接口错误、504 超时）。
- 扫描为后台线程单任务队列（同一时间只允许一个扫描）；进度用线程安全的结构更新，前端每约 500ms 轮询 `GET /api/scan/<jobId>`。扫描算法复用 `scan.py`（如需要给现有扫描函数增加可选 `progress_cb` 回调参数，保持旧调用与输出不变）。
- 结果对象是 JSON 可直接序列化的结构化数据，**唯一权威结构**为：`{ "scanned_at": "<ISO-8601>", "scan": <ScanResult.to_dict()，含既有 root 及全部扁平字段，条目新增 modified_ts>, "path": <PathInspection.to_dict()> }`。`scan` 里的路径是**相对 `root`** 的 `/` 分隔路径（沿用 v1 行为）；界面展示时用 `root` + 相对路径拼出完整路径，`explain` 请求发送拼好的完整路径。服务端启动扫描时传 `top=15`（UI 与摘要共用这 15 条），`large_mb` 用扫描默认值（`DEFAULT_LARGE_MB`）。前端、接口、LLM 摘要都只认这一种结构，不另起名字。

### 5.3 配置文件

- 位置：`~/.devdoctor/config.json`（Windows 即 `C:\Users\<name>\.devdoctor\config.json`），目录和文件在可能时用仅当前用户可读的权限创建。
- 内容：`{ "llm": { "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini", "api_key": "..." } }`，缺省值用于界面占位。
- 环境变量覆盖（优先级最高，方便高级用户/测试）：`DEVDOCTOR_LLM_API_KEY`、`DEVDOCTOR_LLM_BASE_URL`、`DEVDOCTOR_LLM_MODEL`；`DEVDOCTOR_CONFIG_DIR` 可改配置目录（测试用临时目录）。
- API Key 永不回显到前端、永不写日志、永不进 URL；`GET /api/config` 只返回 `has_api_key`。

### 5.4 LLM 调用与「体检医生」输出

- 请求：`POST {base_url去掉末尾斜杠}/chat/completions`，头 `Authorization: Bearer <key>`、`Content-Type: application/json`；体含 `model`、`messages`、`temperature: 0.2`。超时：诊断 60 秒、追问 30 秒。只尝试一次，失败直接返回可读错误。
- 修改时间（mtime）：扫描结果为每个条目补充 `modified_ts`（epoch 秒）——文件条目取自身 mtime；目录条目取**其子树内文件的最新 mtime**（扫描时顺带统计，额外开销很小；取不到则为 `null`）。这是对 v1 `--json` 的**新增字段**，不改变任何已有字段和 CLI 文本输出。界面显示相对时间（如“3 天前”），摘要里换算成 `modified_days`。
- **发给模型的诊断数据（脱敏摘要，控制在约 6–8 KB 内）**：**只有发给 LLM 的数据做脱敏**——家目录前缀替换为 `~`；API 响应保留真实绝对路径（供界面展示、复制和作为 `explain` 请求参数）。摘要包含扫描根路径（脱敏后）、总大小/文件数/目录数/跳过数、最多 15 条大目录（路径+大小+modified_days）、最多 20 条缓存目录（路径+大小+modified_days）、最多 15 条大文件（路径+大小+modified_days）、PATH 统计（条目数、失效数、重复数，及最多 10 条失效项），不含任何文件内容、环境变量值、用户名以外的系统信息。前端在体检报告页和设置页显示一句隐私说明：“只发送目录名、大小、时间等元数据（家目录显示为 ~），不读取也不上传文件内容。”
- **诊断 system prompt 要点**：你是 `devdoctor` 的「电脑体检医生」，冷静、专业、简洁；只做诊断与建议，不执行任何操作；只依据提供的数据，不编造不存在的路径或数字；risk 只能取 `safe`/`caution`（建议项）或 `do_not_touch`（别动项）；必须只输出一个 JSON 对象，不要 Markdown 围栏。要求返回：

```json
{
  "summary": "2-3 句总评",
  "recommendations": [
    {"target": "路径（可用 ~ 开头）", "title": "短标题", "action": "建议动作（只描述，不执行）", "reclaimable": "12.0 GB", "risk": "safe|caution", "reason": "为什么"}
  ],
  "dont_touch": [{"target": "路径或类别", "reason": "为什么别动"}],
  "habits": ["1-3 条长期习惯建议"]
}
```
  约束：`recommendations` 最多 6 条，按优先级排序（安全项在前），`reclaimable` 必须来自数据中的大小；`dont_touch` 2–4 条（例如 `.ssh`、正在使用的项目、系统目录）。后端对模型输出做容错解析：去掉 ```json 围栏、截取第一个 `{` 到最后一个 `}` 再 `json.loads`；解析失败时返回 `ok:false, code:"bad_model_output"` 并附带可读提示（可附原文截断，但不崩）。
- **追问 prompt**：给模型单个条目的信息（名称、路径、类型、大小、最近修改天数、若为 PATH 条目则给该条目字符串），要求用中文 2–4 句回答：这是什么、能不能删/改、删了会怎样、建议怎么做；不要 JSON，直接文本。
- 错误映射（示例文案）：未配置 → 400 `not_configured`“还没有配置在线 LLM，请先在设置里填写 API 地址、Key 和模型。”；401/403 → “API Key 无效或权限不足，请检查设置。”；404 → “接口地址可能不对，请检查 base_url（通常以 /v1 结尾）。”；429 → “请求太频繁或额度不足，请稍后再试。”；超时 → “医生回复超时，请检查网络或稍后重试。”；其他网络错误 → “无法连接 LLM 服务，请检查网络或代理设置。”。

### 5.5 界面（中文，单页）

- **顶栏**：`devdoctor · 电脑体检`，路径输入框（默认 `~` 或上次扫描路径）、「开始体检」主按钮、「设置」按钮；未扫描时的空状态大卡片引导点「开始体检」；扫描中显示进度条/当前路径/已统计文件数。
- **标签页**：总览 / 大目录 / 缓存 / 大文件 / PATH / 体检报告。
  - 总览：指标卡片（总大小、文件数、目录数、缓存合计、PATH 失效/重复数）、Top 5 大目录、体检时间与路径、隐私说明。
  - 大目录 / 缓存 / 大文件：表格（路径、大小、最近修改相对时间），大小人类可读（B/KB/MB/GB）；缓存表额外显示类别徽章；每一行有「这是什么？」按钮（仅配置了 LLM 时显示），点击在行下方就地展开解释面板（加载中/结果/错误+重试）。
  - PATH：失效项与重复项列表，带说明；v2 该页**不做**「这是什么？」按钮（后端 `explain` 接口保留 `kind: "path_entry"` 的能力，留给后续）。
  - 体检报告：未配置 LLM 时显示引导卡片 +「去设置」；已配置时显示「请医生诊断」按钮 → 加载态“医生正在看报告…”→ 渲染诊断：总评段落；「建议处理」卡片（目标路径、可释放空间、风险徽章：安全=绿色 / 谨慎=琥珀色、原因、建议动作，按安全在前）；「先别动」列表（红色/灰色提示）；「生活习惯建议」。右上可「重新诊断」。诊断结果只保存在当前页面内存，刷新后需重跑（不持久化）。
- **设置弹窗**：三个输入框——API 地址（占位示例 `https://api.openai.com/v1`）、模型（占位示例 `gpt-4o-mini` / `deepseek-chat`）、API Key（密码框；已保存时占位“已保存，留空表示不修改”，可勾选清除）；保存后调 `PUT /api/config` 并刷新状态；显示隐私说明。
- 视觉方向（主人已确认草图「体检报告单」版本）：整页是一张**医院检验报告单**——纸白报告单（约 #FCFDFB）配冷灰绿底色（约 #E2E8E1），墨绿主色（#0E5E52），绯红只用于异常/「别动」，琥珀色用于「谨慎」，医生批注用蓝墨色（#1F4E8C）+ 楷体/仿宋风味总评；顶部标题 `电脑体检报告单`（衬线字体）+ 报告编号 + 受检目录/时间/样本元信息；总览用「检验指标」表格（项目/结果/参考说明/↑偏高 标记）而非大数字卡片；诊断结果带一枚旋转的红色圆形「体检专用」印章，处置建议按 01/02/03 有序编号（安全在前、谨慎在后）；表格细线、等宽数字、克制留白；不引外部资源/字体 CDN，系统字体栈；窗口窄于 ~800px 时仍可用即可，不做移动端适配。**主人的要求：v2 先按这个方向做；如果后续做成独立窗口的正式产品，视觉要求要再提高。**
  参考草图（Orca 聊天里的静态 HTML，仅作样式参照，不是实现代码）：`C:\Users\31706\AppData\Roaming\orca\chat-scratch\5d152045c55c0c07e58b5bb33423fef4\devdoctor-v2-mockup-lab-4b7d2c.html`（如不可访问就按上面的文字描述来实现相同结构）。
- 所有展示数据来自接口，不在前端重算扫描；所有用户可见文案中文；防 XSS：路径/模型输出一律用 `textContent`/安全转义，禁止把模型返回的字符串直接 `innerHTML`。

### 5.6 模块划分（建议，具体由计划决定）
- `devdoctor/server.py`：HTTP 服务、路由、静态文件、扫描任务管理、错误映射。
- `devdoctor/llm.py`：配置读写（含 env 覆盖与 `DEVDOCTOR_CONFIG_DIR`）、OpenAI 兼容客户端（`urllib`）、脱敏摘要构造、提示词、JSON 容错解析、错误分类。
- `devdoctor/web/`：`index.html`、`app.js`、`style.css`。
- `devdoctor/cli.py`：新增 `ui` 子命令（`--port`、`--no-open`）。
- 扫描模块的少量扩展（进度回调、结果转 dict）如确有需要，保持既有 CLI 输出不变。
- 测试：`tests/test_llm.py`、`tests/test_server.py`、`tests/test_web_ui.py`（或合并），使用临时配置目录、端口 0、本地假 LLM HTTP 桩或打桩 `urlopen`，**不发真实网络请求**。

### 5.7 边界与安全
- 扫描路径不存在/不是目录 → 立即 400 中文提示，不进入 running。
- 二次点击扫描（有任务在跑）→ 前端禁用按钮；后端 409。
- 端口 0 自动选端口；`--no-open` 供测试/服务器环境使用。
- 页面/接口只绑定 `127.0.0.1`；不处理跨域（同源）；静态文件白名单。
- 模型返回的路径/文字一律当不可信文本渲染（防 XSS）；API Key 不落日志、不回显。
- 卸载/退出：Ctrl+C 结束进程即释放端口；后台扫描线程设为 daemon，不阻止退出。

### 5.8 验证与交付
- 自动化：保留全部现有测试；新增接口测试覆盖：配置读写与 key 不回显、env 覆盖、未配置诊断报错、假 LLM 正常诊断与追问、坏 JSON/错结构容错、上游 401/404/429/超时/断网映射、扫描任务生命周期（运行中/完成/错误/并发 409）、静态资源与首页可访问、**发给 LLM 的载荷脱敏**（家目录变 `~`，且不含文件内容；API 响应本身保留绝对路径）、模型输出校验与规范化。
- 手工验收（worker 在提交前自测并把命令与结果写进报告）：在临时 venv 安装，`devdoctor ui --no-open --port 0` 启动，用 `curl`/Python 请求 `/api/scan` 走完一次真实扫描（对本机一个测试目录），确认进度与结果；用一个本地假 OpenAI 兼容桩（可临时写在测试里）验证 `/api/diagnose`、`/api/explain` 的端到端输出；确认 `devdoctor scan`/`path` 旧行为不变。
- CI 继续 4 个任务全绿，`ruff check .` 干净。
- README 更新：新增「图形界面 (v2)」章节：`devdoctor ui` 用法、界面截图可省略但要有文字描述、LLM 设置与支持的接口格式、隐私说明、常见错误排查。
- 设计稿本身提交到 `docs/superpowers/specs/2026-12-30-v2-ui-llm-design.md`（放在实现 PR 里一起提交）。

## 6. 我做出的决定（主人可纠正）
1. 界面用**浏览器打开的本地网页**（方案 A），不做原生窗口；以后想独立窗口再加壳。
2. LLM 响应**非流式**一次性返回，界面用加载态过渡（后续可升级流式）。
3. 配置存 `~/.devdoctor/config.json`，支持环境变量覆盖；API Key 只在本地后端使用。
4. 诊断是**结构化 JSON**（总评/建议/别动/习惯），追问是纯文本；模型输出解析失败时给可读错误。
5. 每次只允许一个扫描任务；文件路径默认用户家目录；服务只监听 `127.0.0.1`、默认自动开浏览器、`--no-open` 可关。
6. 界面只做中文；不持久化诊断历史；扫描结果在内存中保留最近一次（供刷新恢复）。
7. 清理/整理动作（v3）不在本次范围。

## 7. 设计澄清（评审后拍板）

1. **结果结构**：唯一结构见 5.2——`{scanned_at, root, scan: <v1 扁平 to_dict + modified_ts>, path: <v1 PATH JSON>}`；UI 扫描固定 `top=15`，`large_mb` 用默认。
2. **脱敏范围**：只对发给 LLM 的载荷脱敏（家目录 → `~`）；`/api/*` 响应保留绝对路径。
3. **修改时间**：扫描收集 `modified_ts`（文件取自身；目录取子树内文件最新 mtime），作为 `--json` 和 API 的新增字段；CLI 文本输出不变。
4. **PATH 页**：v2 不给 PATH 条目加「这是什么？」按钮；后端 `explain` 仍接受 `kind: "path_entry"`。
5. **模型输出校验**：容错解析后必须校验结构。顶层不是 JSON 对象或 `summary` 缺失/非字符串 → `bad_model_output`（给可读错误“医生回复格式异常，请重试”，不崩）。其余宽松规范化：`recommendations` / `dont_touch` / `habits` 缺失或非列表 → 空列表；列表里非对象或缺 `target` 的条目丢弃；`title`/`action`/`reason`/`reclaimable` 缺失用空串；`risk` 不在 `safe`/`caution` 的值归为 `caution`；`recommendations` 超过 6 条截断到前 6 条；`dont_touch` 里非对象条目丢弃；所有字符串截断上限（summary 1000 字、reason/action 500 字、title/target 300 字）。响应附带 `generated_at` 与 `model`。
6. **环境变量与界面**：`DEVDOCTOR_LLM_*` 存在时生效值以环境变量为准（界面显示生效值；此时在界面里清空/修改 key 只改配置文件，环境变量仍覆盖）；界面上不必区分来源，README 写明即可。
7. **记住上次路径**：只在内存里记最近一次扫描的路径（刷新页面后若已有 `/api/result`，路径框回填该结果的 `root`）。
8. **PATH 数据放在扫描结果里**：每次扫描完成时顺带跑一次现有 PATH 检查并放进结果的 `path` 字段（`/api/path` 仍可单独获取）。
