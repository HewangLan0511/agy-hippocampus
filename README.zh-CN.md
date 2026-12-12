# `agy-hippocampus` · 海马体本地记忆插件（v2.1）

**[English](./README.md)** · 简体中文

面向 **Google Antigravity** 的**零依赖、纯本地优先、原生兼容 Obsidian** 的跨项目长期记忆插件。完整模拟人类大脑海马体的正向记忆流：**无条件分片捕获 → 48h 越近越细实时工作记忆 → 防膨胀双卡（上锁底卡 + Top-5 动态雷达）→ 确定性底卡成长观察池 → 关键词 + 可选离线语义闪回与 1-hop 联想 → 夜间语义睡眠整理**。

---

## v2.1 核心特性

- **默认零第三方依赖、零常驻 MCP Token 开销**：核心功能仅使用 Python 3.10+ 标准库（`sqlite3`、`json`、`zipfile`、`pathlib`），无需向量数据库、无需后台常驻进程、无需额外 LLM API Key，也不注册常驻 MCP 工具占用上下文。
- **防膨胀物理双卡（`00-Core.md` + `00-Radar.md`）**：
  - **上锁核心底卡 `00-Core.md`（硬红线 ≤ 800 字符）**：只放长期稳定的环境、硬偏好与蒸馏履历；每日/每周自动整理严禁改写，彻底杜绝长期运行后的提示词漂移与膨胀。
  - **动态近况雷达 `00-Radar.md`（脚本确定性生成 Top 5）**：由 `memory_tool.py build-radar --top 5` 自动刷新；第 6 个及以后的项目安稳退居 `02-Projects/` 书架，不占封面字数，聊到关键词或口语外号时按线索自动闪回。
  - *100% 向下兼容*：已有 v1 旧版 `00-Impressions.md` 记忆库无需迁移即可自动回退读取。
- **上锁底卡成长观察池（“AI 听语义 + 脚本做算账”）**：
  - 夜间整理发现新习惯或新要求时，不直接改 `00-Core.md`，而是调用 `memory_tool.py candidate-record` 记入 `01-Profile/core-candidates.json`（自动渲染可读视图 `core-candidates.md`），区分 4 大类（表达/排错/工程/协作）、作用域（`global`/`project`）与动作（`add`/`revise`）。
  - **防刷票与零打扰铁律**：严格要求**跨天且跨会话 ≥ 2 次**才自动晋升 `ready`；单次随口提及满 21 天淡忘、否决冷却 60 天、呈报不搭茬自动静默 7 天绝不追问、活跃池上限 15 条，并用 `core-check` 强校验 800 字符红线。
- **正向数据流 & 48h 实时工作记忆**：
  - **按会话分片收件箱（`98-Inbox/YYYY-MM-DD/<convId8>.jsonl`）**：`Stop` Hook 按窗口分片写入，彻底消除多窗口并发写冲突（完全兼容旧平铺 `*.jsonl`）。
  - **越近越细滑动窗口**：`SessionStart` 兼读 `98-Inbox/` 与 `98-Inbox/processed/`（跨过 23:00 整理不断层），重用户原话轻 AI 客套：`<2h` 高清、`2~24h` 摘要、`24~48h` 极简兜底（总预算 ≤ 700 字）。
  - **并行老窗口热同步**：`PreInvocation` 仅通过轻量 `stat` 检测 mtime 变化，只在其他窗口有新动态时增量注入一次；无变化及稳态工具循环（`invocationNum > 0`）保持 **0 注入、0 写盘**，完整保护 KV Cache。
  - **`/compact` 自愈 + 原话兜底**：检测到上下文压缩检查点后自动重锚双卡，并捞回当前会话压缩前最后 2 轮用户原话，防失忆。
- **三段式混合闪回 + 1-hop 温和联想（可选自备离线 ONNX 模型）**：
  - **第一段（0ms，默认开启）**：按 YAML `aliases` 口语外号与 `keywords` 精准单次闪回。
  - **第二段（按需可选）**：仅当关键词 0 命中且已配置本地 ONNX 向量模型时，触发离线语义补召回（带余弦门槛 + Top1/Top2 领先度防误报，换种说法也能捞回旧项目）。
  - **第三段（<2ms，纯 SQLite）**：沿预计算的 Obsidian `[[双链]]` 与强语义/共享标签连边，最多温和带出 **1 条 1-hop 关联记忆**（不加载 ONNX）。
  - **限时 `until` 自动退场**：笔记 YAML 加 `until: YYYY-MM-DD` 或决策条目末尾加 `[until:YYYY-MM-DD]`，到期次日自动退出雷达与闪回（原文永不删除）。
- **子代理 / Swarm 隔离 + 严格 Fail-Open**：只读 SQLite protobuf 探针自动跳过后台子代理与 Swarm Worker；所有状态写入采用同目录临时文件 `os.replace` 原子替换，异常静默返回 `{}` 绝不阻塞正常对话。
- **禁止擅自冷归档**：`decay` 默认仅做 dry-run 报告，未经用户确认绝不擅自把活跃项目移入 `99-Archive/`。

---

## 快速开始

### 1. 安装

环境要求：**Python 3.10+** 与 **Google Antigravity**。

```bash
git clone https://github.com/HewangLan0511/agy-hippocampus.git
cd agy-hippocampus

# 纯拷贝安装到 ~/.gemini/config/plugins/agy-hippocampus
# 并自动在 ~/AgyMemory 初始化双卡 Obsidian 记忆库模板（不覆盖已有文件）
python scripts/install.py
```

如需自定义记忆库路径（可选）：

```bash
# 可通过环境变量 AGY_MEMORY_VAULT 指定任意目录
python scripts/install.py --vault ~/Documents/AgyMemory
```

直接用 **Obsidian** 打开 `~/AgyMemory` 即可随时查阅、编辑和双链浏览全部记忆笔记。

### 2. 可选：开启离线语义闪回与 1-hop 联想（自选模型，仓库零二进制）

本插件默认零依赖开箱即用，**仓库本身不捆绑任何模型文件**。如果你希望获得“换种说法也能捞出旧记忆 + 1-hop 温和联想”，按自己的语种任选一颗轻量 ONNX 句向量模型即可：

1. **安装可选的本地 CPU 推理依赖**：
   ```bash
   pip install numpy onnxruntime tokenizers
   ```
2. **下载你喜欢的 ONNX 句向量模型**（目录内包含 `model.onnx` 或 `onnx/model_quantized.onnx` + `tokenizer.json`）：
   - **中文推荐**：`Xenova/bge-small-zh-v1.5`（量化版约 24 MB，单次推理 ~2ms）
   - **英文推荐**：`Xenova/bge-small-en-v1.5`（量化版约 33 MB）
   - **多语言推荐**：`Xenova/multilingual-e5-small`（量化版约 118 MB）
3. **配置模型位置**：将模型文件放到 `~/.gemini/config/plugins/agy-hippocampus/models/`，**或者**设置环境变量 `AGY_EMBED_MODEL_DIR` 指向你的模型目录。
   - 可选微调变量：`AGY_EMBED_QUERY_PREFIX`（检索指令前缀，对 `bge`/`e5` 自动识别）与 `AGY_EMBED_POOLING`（`cls` 或 `mean`，自动识别）。
4. **构建派生索引**（缓存存于 `98-Inbox/runtime/semantic_index.sqlite`，自动排除出 Git 与备份，后续随 `build-radar` 增量更新）：
   ```bash
   python ~/.gemini/config/plugins/agy-hippocampus/scripts/memory_tool.py index-build
   python ~/.gemini/config/plugins/agy-hippocampus/scripts/memory_tool.py index-status
   ```
   若日后移除模型目录或未安装依赖，插件会自动静默降级回纯关键词/别名模式，零报错、零阻塞。

### 3. 卸载

```bash
python scripts/install.py --uninstall
```

> 卸载仅移除插件目录，**绝不删除**你的 Obsidian 记忆库数据。

---

## 目录结构

```text
~/AgyMemory/ (或 $AGY_MEMORY_VAULT)
├── 00-Core.md                         # 上锁核心底卡（≤ 800 字符，仅用户确认后修订）
├── 00-Radar.md                        # 脚本自动生成的 Top-5 动态近况雷达
├── 01-Profile/
│   ├── preferences.md                 # 详细环境与开发习惯（默认 pinned 免衰减）
│   ├── core-candidates.json           # 底卡成长观察池权威账本
│   └── core-candidates.md             # 脚本自动渲染的可读观察本
├── 02-Projects/                       # 活跃项目档案（含 summary 与口语 aliases）
├── 03-Decisions/
│   └── README.md                      # 跨项目决策与避坑备忘（默认 pinned 免衰减）
├── 04-Daily/                          # 每日睡眠整理日志（YYYY-MM-DD.md）
├── 98-Inbox/                          # Stop Hook 按会话分片捕获 + 运行态分片
│   ├── YYYY-MM-DD/<convId8>.jsonl
│   ├── runtime/<convId>.json
│   └── processed/
└── 99-Archive/                        # 经用户确认沉降的冷记忆（只归不删，唤醒 2 次自动复活）
```

---

## 常用命令（`scripts/memory_tool.py`）

```bash
python scripts/memory_tool.py init                          # 初始化双卡记忆库模板
python scripts/memory_tool.py build-radar --top 5           # 确定性重建 00-Radar.md
python scripts/memory_tool.py core-check                    # 校验 00-Core.md 800 字红线
python scripts/memory_tool.py candidate-list                # 查看观察中/待转正候选条款
python scripts/memory_tool.py candidate-record \
  --category engineering --scope global --action add \
  --rule "新建 Python 项目默认使用 uv" \
  --evidence "以后默认都用 uv" --session a1b2c3d4           # 记录或合并观察到的习惯
python scripts/memory_tool.py candidate-decide \
  --id engr-123456 --decision promote                       # promote / dismiss / snooze
python scripts/memory_tool.py candidate-gc                  # 清理超期单次观察与到期冷却
python scripts/memory_tool.py search "关键词或自然语言"        # 混合关键词+可选语义检索（--lexical 强制纯关键词）
python scripts/memory_tool.py recall "模糊自然语言线索"        # 语义回想 + 1-hop 联想关联
python scripts/memory_tool.py index-build [--force]          # 构建/增量刷新可选离线 ONNX 语义索引
python scripts/memory_tool.py index-status                   # 查看可选模型与索引缓存状态
python scripts/memory_tool.py rank                          # 查看全库有效热度排行
python scripts/memory_tool.py touch "99-Archive/foo.md"     # 刷新热度（冷归档唤醒 2 次自动复活）
python scripts/memory_tool.py decay                         # 预览半衰期衰减候选（默认 dry-run）
python scripts/memory_tool.py inbox-dump                    # 查看待整理的 98-Inbox（兼容平铺与分片）
python scripts/memory_tool.py inbox-clear                   # 归档已消费的收件箱
python scripts/memory_tool.py commit "memo: sync"           # 提交本地 Git 版本快照
python scripts/memory_tool.py pack-backup                   # 打包备份（默认附带 GEMINI.md 人设）
```

---

## 推荐配合 Antigravity 定时自动化

在 Antigravity 的「自动化」面板中新建两个定时任务即可实现全自动闭环：

1. **每日睡眠整理（每天 23:00）**
   > 激活 `agy-hippocampus` 技能：运行 `memory_tool.py inbox-dump`，按语义主题将有价值的进展、偏好与避坑记录整理进 `01-Profile/`、`02-Projects/`（补齐 `summary` 与 `aliases`）和 `03-Decisions/`，严禁修改 `00-Core.md`；发现新习惯用 `candidate-record` 记入观察本；随后执行 `candidate-gc`、`build-radar --top 5`、写入 `04-Daily/YYYY-MM-DD.md`，最后执行 `inbox-clear`、`commit` 和 `pack-backup`。
2. **每周复盘与衰减体检（每周日 23:30）**
   > 激活 `agy-hippocampus` 技能：运行 `memory_tool.py decay`（仅 dry-run 报告，未经用户确认严禁自动移入 `99-Archive/`），运行 `candidate-gc`、`build-radar --top 5`、`core-check` 并执行 `commit`。

---

## 运行测试

```bash
python -m unittest discover -s tests -v
```

---

## 致谢与协议

Hook 状态机中的只读 SQLite 子代理/压缩点检测、单次闪回去重及分片 Fail-Open 隔离思路参考了 [SparkBubble/agy-soul](https://github.com/SparkBubble/agy-soul)。

本项目基于 [MIT License](./LICENSE) 开源。
