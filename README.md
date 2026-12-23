# shenhai — 严肃社会科学外译中通用 AI Agent Skill

> **English Summary**: `shenhai` is a model-agnostic, cross-agent Skill (compatible with **Claude Code, Codex, Antigravity, Cursor, OpenClaw**, etc.) engineered for translating **serious social science, history, political science, economics, and archival literature** into publication-grade Simplified Chinese. It combines theoretical linguistic guardrails (Halliday SFL, Munday Appraisal Theory, Koselleck *Begriffsgeschichte*, Mona Baker Framing, MQM severity triage, Anti-Over-Editing surgical refinement) with a deterministic Python engineering exoskeleton (PDF/EPUB/FB2/MD semantic chunking, whole-book proper-noun collision scanning, hash-based incremental glossary-drift state machine, hard-gate QA, and open-source Typst publishing).

---

## 一、适用范围与明确非目标（Scope & Non-Goals）

- **核心适用（主方向）**：严肃社会科学、历史学、政治学、经济学、社会学、档案史料与实证学术论文的外译中。
- **明确不适用（Non-Goals）**：
  - **文学、小说、散文、诗歌与情感表达类文本**：`shenhai` 底层遵循严格的命题真值守恒与确定性硬约束（严禁审美再造、严禁替原作者修顺病句或补全省略）。强行套用于文学情感类文本会破坏韵律与情绪张力，即便强推理 Agent 自主修补仍易失真。
  - **计算机工程、软件文档、工程造价及商业合同**：不作专门覆盖。逻辑结构近似的文档套用时偶有不错表现，但结果具有随机性，不建议作为主力规程依赖。

---

## 二、为什么需要 `shenhai`？（裸大模型直译 vs `shenhai` 实战对照）

通用大模型译严肃社科的致命伤不是“不通顺”，而是**过度润色导致学术失真**与**长书工程漂移**：

| 常见隐形死穴 | 裸大模型典型直译 ❌ | 挂载 `shenhai` 后 ✅ | 触发的核心机制 |
|---|---|---|---|
| **限定语吞噬**（通顺但论点已毁） | 原文：`Only about 30,000 records survived.`<br>❌ “有约 3 万份档案得以留存。” | ✅ “**仅有**约 3 万份档案得以留存。” | 冲突排序 `信 > 通顺` + §3.3 四类限定语抽比（MQM Critical） |
| **引述姿态齐平 & 批判靶标被修顺** | 原文：`The commission claimed that "at least 80 percent remain operational" [sic], yet newer estimates merely suggest a possible link.`<br>❌ “委员会指出至少 80% 仍可运转，但最新研究证明只存在联系。” | ✅ “该委员会**声称**‘至少有 80% 仍可正常运转’`[原文如此]`，但较新估算**仅表明**存在一种**可能的**关联。” | Munday 评价级差保护 + 批判靶标防修复 + Baker 框架保真 |
| **概念史时代错置 & 逗号小数误读** | 原文（德文）：`sank der Index um -12,5% auf 1.234,56 Punkte`（配词汇表：`Reichswirtschaftsministerium` → 帝国经济部）<br>❌ 译成“德国经济部”、漏掉负号或把逗号小数误读为千分位 | ✅ `check.py --decimal comma` 自动拦截双语术语漂移与数字/负号集合差；中途改术语时 `state.py plan` 仅精准重标受影响切片 | `check.py` 双语硬门禁 + `state.py` Hash 增量术语脏检测 |

---

## 三、核心架构（认知护城河 × 确定性外骨骼）

1. **低常驻上下文 + 防串读路由**
   - `SKILL.md` 精炼至 ~200 行核心热路径；长尾体例手册与 **14 册独立语种分册**（俄/英/德/法/日/波兰/西/意/芬/瑞典/韩/繁简港台/古籍/通用）严格遵循**单次仅加载 1 册**，杜绝不同语种被动语态与标点方向互相串读。
2. **2025–2026 学术与工程前沿落地**
   - **动态切片术语子集注入**（`scripts/state.py context`）：按当前切片原文精准抽取命中的词条子集 + 章节面包屑 + 前文只读衔接，不再将数百条全书词汇表硬灌进上下文稀释注意力。
   - **手术刀式低负荷修订（Anti-Over-Editing）**：精校阶段禁止全文自由重写，仅对命中 MQM Critical/Major/Minor 具体缺陷的句子做定点修复，防止越校越平庸。
   - **概念史与叙事框架保真**：融入 Reinhart Koselleck 概念史（防时代错置）与 Mona Baker 叙事框架（防定性标签偏移）。
3. **跨平台确定性 Python 工具链（`scripts/`）**
   - `prep.py`：支持 **PDF / EPUB / FB2 / MD**，PDF 自动跨页缝合与图版浮动落位，每块附带 `prev_context_readonly`，支持 `--request <json>` 防 Shell 注入。
   - `names.py`：全书专名提取 + 同姓不同人 + 编辑距离=1 的字形近似碰撞预警（支持 `--lang auto`）。
   - `state.py`：Hash 增量重译状态机（`plan` / `record` / `context`），中途改词汇表精准检出 `glossary_term_mismatch` 脏切片。
   - `clean.py`：确定性后处理清洗（PUA 书名号替换、孤立物理页码剥离、Markdown 表格列错位修复）。
   - `check.py`：统一硬门禁（双语数字 Counter + 中文 `第X章` 序数归一化 + 双语术语校验 + 脚注连续性 + 四类括号 + AI 寒暄/外文残词/孤立页码/断图/相邻重复行）。
   - `batch_translate.py`：可选四道硬锁并发双阶段批译引擎（探针防污染熔断 → 动态子集初译 → 手术刀精校 → 门禁原子锁），**不锁死任何模型或厂商**。
   - `build_typst.py`：开源 Typst 出版级成书（`book` / `paper` 双版式、学术三线表、标题 `sticky: true` 防孤行）。

---

## 四、通用跨 Agent 挂载方式

本仓库遵循开放 Agent Skills 标准，内置 `SKILL.md`、`AGENTS.md`、`CLAUDE.md` 与 `.claude-plugin/marketplace.json`，零厂商锁定：

- **Claude Code / Codex / Antigravity / Cursor / OpenClaw**：
  将本仓库克隆或软链到对应工具的 `skills/shenhai` 目录（如 `~/.claude/skills/shenhai`、`~/.codex/skills/shenhai`、`~/.agents/skills/shenhai`）即可自动发现触发。

### 开源依赖与字体说明
- **Python 开源依赖**（Python >= 3.10）：`pip install pypdf pymupdf`
- **推荐开源外部工具**：`Typst`、`Pandoc`；扫描 PDF 可按需配合开源 `MinerU`、`Tesseract` 或 `poppler`（其他工具请用户自行选择）。
- **字体说明**：默认使用纯开源字库回退链（如 `Source Han Serif SC` / `Noto Serif CJK SC`、`Source Serif 4`、`STIX Two Math`、`Zhuque Fangsong`、`Source Han Sans`、`DejaVu Sans Mono`）。**如需使用其他自定义字体，请用户自行选择**，并通过 `--font-dir "<字体目录>"` 或环境变量 `SHENHAI_FONT_DIR` 挂载（支持在字体目录内放置可选 `font_profile.json` 自定义字族映射）。

---

## 五、1 分钟快速验证

```bash
# 1. 环境体检
python scripts/env_check.py

# 2. 运行全部 8 项自动化回归测试（涵盖 EPUB 解析、增量术语脏检测、德/俄门禁与 Typst 成书编译）
python tests/test_shenhai.py
```

---

## License

[MIT](LICENSE)
