# `agy-hippocampus` · 海马体本地记忆插件

**[English](./README.md)** · 简体中文

面向 **Google Antigravity** 的**零依赖、纯本地优先、原生兼容 Obsidian** 的跨项目长期记忆插件。架构模仿人类大脑海马体的三层记忆巩固机制：**表层印象 + 线索单次闪回 + 夜间睡眠整理 + 半衰期衰减与能力蒸馏**。

---

## 核心特性

- **零第三方依赖、零常驻 MCP Token 开销**：仅使用 Python 3.10+ 标准库（`sqlite3`、`json`、`zipfile`、`pathlib`），无需向量数据库、无需后台常驻进程、无需额外 LLM API Key，也不注册常驻 MCP 工具占用上下文。
- **人类三层记忆模型**：
  1. **表层印象卡（`00-Impressions.md`，≤ 2000 字符）**：`SessionStart` 自动加载；长对话执行 `/compact` 压缩后由 `PreInvocation` 自动检测检查点并重新锚定。
  2. **关键词单次闪回（`PreInvocation`）**：用户消息提及已知项目、避坑决策或归档笔记关键词时，自动单次注入精简摘要（每轮 ≤ 2 条、≤ 900 字，同会话按 ID 去重）；稳态工具循环（`invocationNum > 0`）做到 **0 注入、0 写盘**，完整保护 KV Cache。
  3. **增量去噪捕获与睡眠整理（`Stop` + `memory_tool.py`）**：每轮对话结束由 `Stop` Hook 按会话分片游标增量提取去噪摘要写入 `98-Inbox/`；配合 Antigravity 定时自动化（如每晚 23:00）自动整理进 Obsidian 笔记、执行差异化半衰期衰减、蒸馏能力履历并生成 Git/压缩包快照。
- **子代理 / Swarm 隔离保护**：三个 Hook 均通过只读 SQLite protobuf 探针识别后台子代理与 Swarm Worker 并自动跳过，不浪费 Token、不污染 `98-Inbox/`。
- **单写者分片 + 原子写 + 严格 Fail-Open**：每个会话状态独立分片保存于 `98-Inbox/runtime/<convId>.json`，全部采用同目录临时文件 `os.replace` 原子写入；所有 Hook 外层严格 Fail-Open，异常时静默输出 `{}`，绝不阻塞正常对话。
- **人设 + 记忆一体化打包**：`memory_tool.py pack-backup` 默认把记忆库与 `~/.gemini/config/GEMINI.md` 一并打包（附 `_persona/RESTORE.md` 还原指引），换设备轻松完整复现。

---

## 快速开始

### 1. 安装

环境要求：**Python 3.10+** 与 **Google Antigravity**。

```bash
git clone https://github.com/HewangLan0511/agy-hippocampus.git
cd agy-hippocampus

# 纯拷贝安装到 ~/.gemini/config/plugins/agy-hippocampus
# 并自动在 ~/AgyMemory 初始化 Obsidian 记忆库模板（不覆盖已有文件）
python scripts/install.py
```

如需自定义记忆库路径（可选）：

```bash
# 可通过环境变量 AGY_MEMORY_VAULT 指定任意目录
python scripts/install.py --vault ~/Documents/AgyMemory
```

直接用 **Obsidian** 打开 `~/AgyMemory` 即可随时查阅、编辑和双链浏览全部记忆笔记。

### 2. 卸载

```bash
python scripts/install.py --uninstall
```

> 卸载仅移除插件目录，**绝不删除**你的 Obsidian 记忆库数据。

---

## 目录结构

```text
~/AgyMemory/ (或 $AGY_MEMORY_VAULT)
├── 00-Impressions.md        # 表层印象卡（≤ 2000 字符，启动与压缩后自动注入）
├── 01-Profile/
│   └── preferences.md       # 环境、开发习惯与偏好（默认 pinned 免衰减）
├── 02-Projects/             # 活跃项目档案（半衰期：30 天）
├── 03-Decisions/
│   └── README.md            # 跨项目决策与避坑备忘（默认 pinned 免衰减）
├── 04-Daily/                # 每日睡眠整理日志（YYYY-MM-DD.md）
├── 98-Inbox/                # Stop Hook 自动去噪捕获的增量对话 + 分片状态
│   ├── runtime/<convId>.json
│   └── processed/
└── 99-Archive/              # 半衰期衰减沉降的冷记忆（只归不删，可检索、唤醒 2 次自动复活）
```

---

## 常用命令（`scripts/memory_tool.py`）

```bash
python scripts/memory_tool.py init                       # 初始化记忆库模板
python scripts/memory_tool.py search "关键词"             # 按热度与时间权重检索
python scripts/memory_tool.py rank                       # 查看全库有效热度排行
python scripts/memory_tool.py touch "99-Archive/foo.md"  # 刷新热度（冷归档唤醒 2 次自动复活）
python scripts/memory_tool.py decay                      # 预览半衰期衰减候选
python scripts/memory_tool.py decay --apply              # 执行沉降归档到 99-Archive/
python scripts/memory_tool.py inbox-dump                 # 查看待整理的 98-Inbox 增量
python scripts/memory_tool.py inbox-clear                # 归档已消费的收件箱
python scripts/memory_tool.py commit "memo: sync"        # 提交本地 Git 版本快照
python scripts/memory_tool.py pack-backup                # 打包备份（默认附带 GEMINI.md 人设）
```

---

## 推荐配合 Antigravity 定时自动化

在 Antigravity 的「自动化」面板中新建两个定时任务即可实现全自动闭环：

1. **每日睡眠整理（每天 23:00）**
   > 激活 `agy-hippocampus` 技能：运行 `memory_tool.py inbox-dump`，将有价值的进展、偏好与避坑记录整理进 `01-Profile/`、`02-Projects/`、`03-Decisions/` 和 `00-Impressions.md`（控制 ≤ 2000 字符），写入 `04-Daily/YYYY-MM-DD.md`，随后执行 `inbox-clear`、`commit` 和 `pack-backup`。
2. **每周衰减沉降与能力蒸馏（每周日 23:30）**
   > 激活 `agy-hippocampus` 技能：运行 `memory_tool.py decay --apply` 将低热度旧项目沉降到 `99-Archive/`，先将其 `capability` 能力关键词蒸馏进 `00-Impressions.md`，最后执行 `commit`。

---

## 运行测试

```bash
python -m unittest discover -s tests -v
```

---

## 致谢与协议

Hook 状态机中的只读 SQLite 子代理/压缩点检测、单次闪回去重及分片 Fail-Open 隔离思路参考了 [SparkBubble/agy-soul](https://github.com/SparkBubble/agy-soul)。

本项目基于 [MIT License](./LICENSE) 开源。
