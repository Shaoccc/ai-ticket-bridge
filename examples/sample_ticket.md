---
ticket_id: T-20261208-demo-01
project: demo-project
priority: low
auto_commit: false
---

# [工单] 在 demo-project 写一个 hello.txt

## 1. 核心目标与非目标
- **要解决的问题**：验证网页派单 → 本地 Receiver → Worker/agy 全链路。
- **完成标准（DoD）**：工作区根目录出现 `hello.txt`，内容为一行 `hello from ticket bridge`。
- **明确不做（Out of Scope）**：不修改 `_bridge` 代码；不提交 git；不删除其它文件。

## 2. 上下文与现状约束
- **技术栈与环境**：纯文本文件，Windows 路径 `D:\ai-tickets\demo-project`。
- **相关现有文件**：无。
- **硬性约束**：只新建 `hello.txt`。

## 3. 架构与数据结构设计
- **核心流程**：创建文件并写入固定字符串。

## 4. 原子化执行任务清单（按依赖顺序）
> 客户端 AI 必须按顺序逐项完成，每完成一项在对应方框标记 `[x]` 并验证。

- [ ] **Task 1: 创建 hello.txt**
  - **涉及文件**：`hello.txt`（新建）
  - **具体要求**：写入恰好一行：`hello from ticket bridge`
  - **自检方式**：读取文件内容等于该字符串

## 5. 边界条件与异常处理
- 若文件已存在 -> 覆盖为上述内容

## 6. 端到端验收测试
1. **正常路径**：打开 `hello.txt` -> 内容为 `hello from ticket bridge`
