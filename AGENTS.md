# shenhai 外译中操作规程 — 通用 AI Agent 入口（v2.4 Pure Social Science）

本文件适用于所有支持 `AGENTS.md` / Agent Skills 标准的 AI Agent（Codex、Antigravity、Cursor、OpenClaw 等）。核心规程位于同目录 `SKILL.md`。

## 1. 适用边界（严禁越界滥用）
- **主方向**：严肃社会科学、历史学、政治学、经济学、社会学、档案文献与学术论文的外译中。
- **明确不适用**：文学小说/情感散文、计算机工程、工程造价。强行将严肃社科的命题真值硬约束套用于文学情感类文本，会破坏隐喻与文采；用于其他逻辑近似领域的结果亦具随机性。

## 2. 最小上下文按需加载顺序（防串读铁律）
1. **必读**：`SKILL.md`（热路径核心协议：边界声明、三正交基底、九条硬约束、防 Shell 注入、CLI 工具链与完整路由表）。
2. **按需单册加载**（单次严格只加载对应的 **1 册**语种分册，严禁同时加载多册语种分册）：
   - 语种分册：`references/语种分册-<语种>.md`（共 14 册）。
   - 建纲领/词汇表、档案引证、校勘标记、成书体例：按需查阅 `references/规程细则-专名引文出处与成书体例.md`。
   - Typst 排版成书：查阅 `references/出版级Typst中译本排版与图表铁律.md`。
   - 命中特定社科专题（硕士论文级标准、历史报刊、战后档案、苏俄军史/党史）：按 `SKILL.md` §6 路由表仅加载对应 1 册。
3. **逐书文件**：整书任务优先检查项目目录是否已有 `[书名]_翻译纲领.md` 与 `[书名]_词汇表.md`；无则从 `templates/` 初始化，不跳过全书专名提取。

## 3. 确定性工具链（`scripts/`）
所有预处理、专名扫描、增量状态追踪、清洗、硬门禁与成书均经由 `scripts/auto_pipeline.py` 或独立脚本执行（含特殊字符参数时优先写 `request.json` 通过 `--request` 传入）：
- `scripts/prep.py`：语义底本清洗与切块（支持 PDF / EPUB / FB2 / MD，跨页缝合 + 图版浮动 + 只读上文）。
- `scripts/extract.py`：传统逐页提取与章节边界识别（自动探测 `TESSDATA_PREFIX` 或本机高精度 OCR 模型）。
- `scripts/names.py`：全书专名与同姓/字形近似碰撞扫描（支持 `--lang auto`）。
- `scripts/state.py`：基于 Hash 的增量重译与术语变更脏检测状态机（`plan` / `record`）。
- `scripts/clean.py`：确定性后处理清洗（PUA 替换、孤立页码剥离、Markdown 表格列错位自动修复）。
- `scripts/check.py`：统一硬门禁（双语数字 Counter、中文序数归一化、双语术语漂移、脚注/括号/嵌套括号、九项终稿交付门禁；支持 `--root` 与 `--file`）。
- `scripts/batch_translate.py`：可选四道硬锁并发双阶段批译引擎（不锁死模型与厂商）。
- `scripts/build_typst.py`：开源 Typst 成书引擎（`book`/`paper` 双版式、学术三线表、标题防孤行、默认纯开源字体，自定义字体由用户自行选择并经 `--font-dir` / `SHENHAI_FONT_DIR` 挂载）。
- `scripts/env_check.py`：跨平台开源依赖与环境体检。
