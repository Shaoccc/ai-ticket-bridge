# AI Ticket Bridge

把网页 AI（Gemini、DeepSeek 等）对话里生成的「工单」一键派发到本机，由本地命令行代码 AI（agy / CodeBuddy / Codex）异步执行，执行完成后把回执填回**原对话**的输入框（只填入，不自动发送）。

适用场景：在网页上和 AI 讨论、拆解需求，收敛后生成标准工单；本机的代码 AI 在你的仓库里真正动手改代码；做完后回到网页对话继续讨论。

> 目前仅支持 Windows。

## 架构

```text
┌──────────────────────────┐    HTTP (127.0.0.1:47821, Bearer token)    ┌──────────────┐
│ Chrome 扩展               │ ───────────────────────────────────────▶ │   Receiver   │
│  · 网页右下角「派单」条     │   POST /tickets                          │  落盘到       │
│  · 侧栏（Side Panel）      │ ◀─────────────────────────────────────── │  <project>/  │
│    工单 / 设置 两个页签    │   GET /receipts, /ticket-status, ...      │  inbox/      │
└──────────────────────────┘                                           └──────┬───────┘
                                                                             │ 文件
┌──────────────────────────┐                                           ┌──────▼───────┐
│ 桌面控制台（tkinter）      │  启动 / 停止 / 查看日志                     │    Worker    │
│  Receiver · Worker ·      │ ────────────────────────────────────────▶ │ 串行取单，    │
│  执行日志 · 设置           │                                          │ 调用 CLI      │
└──────────────────────────┘                                           └──────┬───────┘
                                                                             │ agy / codebuddy / codex
                                                                      ┌──────▼───────┐
                                                                      │ 项目工作区    │
                                                                      │ done/ failed/ │
                                                                      └──────────────┘
```

- **Chrome 扩展**（Manifest V3）：在已配置的网页 AI 站点右下角注入「派单」条，从对话中取出工单代码块发送给 Receiver；点工具栏图标打开右侧**侧栏**（Side Panel，可在侧栏标题旁点钉住图标固定）。侧栏分「工单」（进行中的工单、待回填回执）和「设置」（Receiver 地址、Token、网页站点）两个页签。派单后页面会显示「处理中」状态，完成变绿、失败变红。
- **Receiver**：只监听 `127.0.0.1` 的小型 HTTP 服务（Python 标准库），校验 token 后把工单写入对应项目的 `inbox/`，并提供项目列表、回执、工单状态等只读接口。
- **Worker**：轮询各项目 `inbox/`，把工单移到 `doing/`，串行调用配置的执行器 CLI，根据结果归档到 `done/` 或 `failed/`。
- **桌面控制台**：Python + tkinter 图形界面，用来启动/停止 Receiver 和 Worker、查看执行日志、添加项目、切换默认执行器、管理网页站点。

## 快速开始

### 1. 准备

- Windows
- Python 3.13（只用标准库，无需 `pip install`）
- Chrome / Edge 等 Chromium 内核浏览器
- 至少一个本地 CLI 执行器：`agy`（Antigravity CLI）、`codebuddy` 或 `codex`

### 2. 获取代码

建议把仓库放在 `D:\ai-tickets\_bridge`（本文档的路径都按这个约定写；放在别处也可以，代码按自身位置找配置）。

```powershell
git clone https://github.com/Shaoccc/ai-ticket-bridge.git D:\ai-tickets\_bridge
cd D:\ai-tickets\_bridge
```

### 3. 配置

```powershell
Copy-Item config\config.example.json config\config.json
python -c "import secrets; print(secrets.token_urlsafe(24))"
```

编辑 `config\config.json`：

- 把 `"token"` 的 `CHANGE_ME` 换成上面生成的随机值。
- `tickets_root`：工单根目录，默认 `D:\ai-tickets`。
- `project_workspaces`：`项目名 → 执行器实际改代码的仓库路径`。
- `executors.*.executable`：示例写的是命令名（`agy` / `codebuddy` / `codex`），Worker 会在 PATH 中查找；找不到时改成绝对路径。

`config\config.json` 含 token，已被 `.gitignore` 忽略，**不要提交**。

### 4. 启动 Receiver 和 Worker

双击 `start-console.bat` 打开桌面控制台，分别启动 **Receiver** 和 **Worker**。

也可以不用控制台，分别双击 `start-receiver.bat`、`start-worker.bat`（或运行对应的 `.ps1`）。

### 5. 加载 Chrome 扩展

1. 打开 `chrome://extensions`，开启「开发者模式」。
2. 「加载已解压的扩展程序」→ 选择仓库里的 `chrome-extension` 目录。
3. 点工具栏上的扩展图标打开侧栏，在「设置」页填入与 `config.json` 相同的 token 并保存。
4. 如需在 Gemini / DeepSeek 以外的站点派单，在「设置」页添加域名，点「授权并启用」，在 Chrome 弹窗中允许访问。

### 6. 给网页 AI 添加派单 Skill

网页 AI 本身不知道本项目的工单格式。把 `examples/gemini-gem-instructions.txt` 作为 Skill（系统指令）保存到网页 AI 里，之后每次对话选用它，它就会在你说「派单」或「导出工单」时输出标准工单代码块。

> 这个文件名里的 `gem` 是历史命名：Gemini 已把 **Gems** 过渡为 **Skills**（个人账号从 2026 年 11 月开始），本文统一叫 Skill。

#### Gemini：用官方 Skill

1. 打开 [Gemini](https://gemini.google.com/) 并登录（Skill 需要已登录、年满 18 岁的个人账号；工作/学校账号开放较晚）。
2. 在左侧边栏点 **Customize（自定义）**，再点页面顶部的 **Skills**。如果侧栏里没有 Customize，先点 **More（更多）**。界面文案可能随改版变化：找不到时，在侧栏或设置里找 **Skills / Gems / 自定义指令**。
3. 在 Skills 页顶部点 **Create（创建）→ Create manually（手动创建）**，新建一个 Skill。
4. 填写：
   - **名称**：建议 `ticket-dispatch`（Gemini 会把名称规范成小写、用连字符连接的形式）。
   - **描述**：写清什么时候用，例如：`当用户讨论开发需求，并说「派单」或「导出工单」时使用，用于输出标准工单。` Gemini 主要根据名称和描述判断是否自动启用 Skill。
   - **指令（Instructions）**：用文本编辑器打开本仓库的 `examples/gemini-gem-instructions.txt`，把**全文**复制粘贴进去。
5. 点 **Create** 保存。
6. 新建一个对话，在输入框输入 `/` 再选这个 Skill（官方说明以后会改为 `@`）；也可以直接让 Gemini 按描述自动启用。和它讨论需求，收敛后对它说「派单」或「导出工单」，它应只输出一个 <code>```markdown</code> 工单代码块。
7. 在页面右下角的扩展派单条选择项目，点「派发工单」（见下一节）。

不想建 Skill 时，也可以把该文件内容直接贴进当轮对话当临时指令，但每次新对话都要重贴；用 Skill 更省事。

#### DeepSeek：借助第三方扩展 DeepSeek++

DeepSeek 网页本身不一定有和 Gemini 一样的 Skill 功能。作者自测时的做法是：另外安装第三方浏览器扩展 **DeepSeek++**（[Chrome 应用商店](https://chromewebstore.google.com/detail/deepseek++/kdmpkkahkhdmdhfkdihkopikgcocbpbf)，[GitHub](https://github.com/zhu1090093659/deepseek-pp)），再用它的 Skill 功能：

1. 安装 DeepSeek++，打开 [DeepSeek](https://chat.deepseek.com/) 并登录。
2. 打开 DeepSeek++ 的侧边栏，进入 **Skill** 页，新建一个自定义 Skill。
3. 把 `examples/gemini-gem-instructions.txt` 的**全文**作为该 Skill 的指令填入并保存。
4. 在 DeepSeek 输入框输入 `/`，选择这个 Skill，再正常讨论需求；说「派单」或「导出工单」即可得到工单代码块。
5. 用页面右下角的扩展派单条派发。

> DeepSeek++ 是第三方扩展，**不是本仓库提供**，本项目也不依赖它；是否安装、安装后的风险由你自己判断和承担。不想装扩展时，可以每轮把 `gemini-gem-instructions.txt` 的内容手动粘贴到对话里。

### 7. 派一单

1. 按上一节给网页 AI 添加派单 Skill，和它讨论需求，收敛后说「派单」或「导出工单」，让它输出工单代码块（格式见 `examples/sample_ticket.md`）。
2. 页面右下角「派单」条选择项目，点「派发工单」。页面会显示「处理中」。
3. Worker 执行完后，状态变为「已完成」；在页面或侧栏点「打开原对话并填入」，回执会填入原对话输入框，由你确认后手动发送。

## 目录结构

仓库：

```text
ai-ticket-bridge/
├─ chrome-extension/          # Chrome 扩展（Side Panel + 网页派单条）
│  ├─ manifest.json
│  ├─ background.js
│  ├─ content.js / content.css
│  ├─ sites.js
│  └─ sidepanel.html / sidepanel.js
├─ console/app.py             # 桌面控制台（tkinter）
├─ receiver/spec_receiver.py  # 本机 HTTP Receiver
├─ worker/ticket_worker.py    # 工单 Worker
├─ config/
│  └─ config.example.json     # 示例配置，复制为 config.json 后修改
├─ examples/
│  ├─ sample_ticket.md            # 工单格式样例
│  ├─ gemini-gem-instructions.txt # 给网页 AI 的派单指令
│  └─ smoke_test_receiver.py      # Receiver 冒烟测试
├─ start-console.bat          # 启动桌面控制台（推荐）
├─ start-receiver.bat / .ps1  # 单独启动 Receiver
├─ start-worker.bat / .ps1    # 单独启动 Worker
├─ LICENSE
└─ README.md
```

运行时数据（不在仓库中）：

```text
D:\ai-tickets\
├─ _bridge\                   # 本仓库
│  ├─ logs\                   # 每张工单的执行日志、Receiver/Worker 输出
│  ├─ run\                    # pid 文件
│  └─ backups\                # 控制台修改配置前的备份
└─ <project>\                 # 每个项目一个目录（不要以 _ 开头）
   ├─ inbox\                  # 新派发的工单
   ├─ doing\                  # 正在执行
   ├─ done\                   # 成功（含「执行总结」）
   └─ failed\                 # 失败（附流水线日志）
```

## 项目

- 每个项目对应 `tickets_root` 下的一个目录，包含 `inbox` / `doing` / `done` / `failed`。
- 新增项目：在桌面控制台菜单 **项目 → 添加项目…** 选择该项目的代码仓库，会自动创建工单目录并写入 `project_workspaces`；也可以手动建目录并编辑 `config.json`。
- 项目未在 `project_workspaces` 中配置时，Worker 把 `tickets_root\<项目名>` 当作工作区。
- 未知项目不会被静默接收，Receiver 返回 HTTP 400。
- `project_workspaces` 的修改会被 Receiver / Worker 热加载，无需重启；修改 token、端口后需要重启 Receiver。

## 配置说明

| 字段 | 说明 |
| :--- | :--- |
| `tickets_root` | 工单根目录 |
| `host` / `port` | Receiver 监听地址，默认 `127.0.0.1:47821`。不建议改成对外地址 |
| `token` | 扩展和 Receiver 之间的共享密钥，请求头 `Authorization: Bearer <token>` |
| `allow_origins` | Receiver 的 CORS 允许来源；保存网页站点时会自动同步 |
| `project_workspaces` | 项目名 → 工作区路径 |
| `executor.default` / `executor.per_project` | 默认执行器 / 按项目指定执行器 |
| `executors` | 各执行器的 `type`（`agy` / `codebuddy` / `codex`）、`executable`、`extra_args`、`timeout_seconds` |
| `web_sites` | 显示派单条的网页：`host_suffixes`（域名后缀）、`url_prefixes`（URL 前缀） |
| `worker.visible` / `worker.open_log_viewer` | Worker 窗口与接单时的日志跟踪窗口 |
| `git` | 接单前的 git 分支策略，见下 |
| `worker_poll_seconds` | Worker 扫描 `inbox/` 的间隔 |

## 执行器

选择规则：`executor.per_project[<项目名>]` → `executor.default` → `agy`。

| 执行器 | 非交互方式 | 跳过确认的参数 |
| :--- | :--- | :--- |
| agy（Antigravity CLI） | `agy -p "<prompt>"` | `--dangerously-skip-permissions` |
| CodeBuddy | `codebuddy -p` | `-y` |
| Codex | `codex exec ... -`（提示词经 stdin 传入） | `--dangerously-bypass-approvals-and-sandbox`；较温和的是 `-s workspace-write` |

可以在桌面控制台 **项目 → 默认执行器…** 切换，或直接编辑 `config.json`。

> ⚠️ 跳过确认的参数会让 CLI 不经询问就执行命令、修改文件。只在你信任的仓库和工单上使用。

**成功判定**：执行器退出码为 0，且工单文件末尾出现 `## 执行总结`；否则工单移入 `failed/`。

## Git 策略

`git.enabled: true` 时，Worker 接单前若工作区是 git 仓库，会尝试 `git checkout -b ticket/<ticket_id>`（已存在则切换过去）。
默认 `fail_if_dirty: true`：工作区有未提交改动时工单直接进 `failed/`，避免覆盖你的改动。

## 网页站点

默认支持 `gemini.google.com` 和 `chat.deepseek.com`。添加新站点：

1. 在桌面控制台 **项目 → 网页站点…**，或扩展侧栏「设置」页添加域名并保存（写入 `config.json` 的 `web_sites`）。
2. 在扩展侧栏点「授权并启用」，允许 Chrome 访问该站点。
3. 刷新该站点页面，右下角出现派单条。

扩展不会申请 `<all_urls>`；新站点通过可选权限按需授权。

## Receiver 接口

均监听 `http://127.0.0.1:47821`，除 `/health` 外都需要 Bearer token。

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| GET | `/health` | 健康检查 |
| GET | `/projects` | 项目列表（派单条下拉框使用） |
| POST | `/tickets` | 派发工单，写入 `<project>/inbox/` |
| GET | `/receipts` | 已完成、待回填的回执 |
| GET | `/ticket-status` | 查询某张工单当前在 inbox / doing / done / failed |
| GET/POST | `/web-sites` | 读取 / 保存网页站点列表 |

用 curl / PowerShell 测试：

```powershell
$TOKEN = (Get-Content .\config\config.json -Raw | ConvertFrom-Json).token
$body = @{
  project = "demo-project"
  source_url = "https://gemini.google.com/app/demo"
  content = (Get-Content .\examples\sample_ticket.md -Raw)
} | ConvertTo-Json -Depth 5

Invoke-RestMethod -Uri http://127.0.0.1:47821/tickets -Method POST `
  -Headers @{ Authorization = "Bearer $TOKEN" } `
  -ContentType "application/json; charset=utf-8" `
  -Body $body
```

也可以运行 `python examples\smoke_test_receiver.py`。

## 工单格式

工单是一份 markdown，顶部是 YAML frontmatter（`ticket_id`、`project`、`priority`、`auto_commit`），正文包含目标与 Out of Scope、上下文、设计、按依赖排序的原子任务清单、边界条件和验收测试。完整样例见 `examples/sample_ticket.md`。

## 已知限制

- 仅支持 Windows。
- 回执填入依赖网页输入框的 DOM 结构，属于尽力实现；失败时可手动复制 `done/` 里的「执行总结」。
- Receiver 只绑定 `127.0.0.1`，不支持远程访问。
- 没有 Windows 服务 / 开机自启，需要手动启动。
- Worker 串行执行工单，一次只处理一张。

## 许可证

[MIT](LICENSE) © 2026 Shaoccc