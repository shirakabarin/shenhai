#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check.py — shenhai 严肃社科统一硬核查与交付门禁 (v2.5 Hardened)

加固修复（吸收 Codex 独立审计证据）：
  1. 真实栈式括号校验（BRACKET_STACK_ERROR）：精准捕获反序 `）（`、交叉嵌套与未闭合行号；
  2. 非空与极端截断门禁（EMPTY_TARGET / MISSING_REQUIRED_SOURCE）：杜绝空译稿或无底本假通过；
  3. 译者注数字隔离：剥离 `[^译n]` 引用、译者注定义块及 `〔译注：...〕` 后再核对双语数字，
     配合中文 `第X章` 序数归一化，彻底消除合法译注引发的数字集合差假阳性；
  4. 精确 `rule_id` 输出：所有硬伤均带机器可读 `rule_id`（供自动化回归精准断言）；
  5. 收紧 AI 寒暄正则：不再误杀正常正文开头如“这是史料。”。

退出码：0 无硬伤 / 3 存在硬伤需处理 / 1 参数或文件错误
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------- 抽取规则

NUM_RE = re.compile(
    r"(?<!\d)[−+-]?\d+(?:[ \u00a0\u202f_]\d{3}(?!\d)|[.,]\d+)*"
    r"(?:[eE][+−-]?\d+)?(?:[ \t\u00a0\u202f]*[%％‰])?"
)
SENT_SPLIT_RE = re.compile(r"[。！？!?]+(?=\s|$|[\u4e00-\u9fff])")
PARA_SPLIT_RE = re.compile(r"\n\s*\n")

NOTE_REF_RE = re.compile(r"\[\^(译?\d+)\]")
NOTE_DEF_RE = re.compile(r"^[ \t]{0,3}\[\^(译?\d+)\]:", re.MULTILINE)
SAME_AS_ABOVE_RE = re.compile(r"同上|同前注|Ibid\.?|ibid\.?|op\.\s*cit")
UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")

CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_ORDINAL_RE = re.compile(r"第([一二三四五六七八九十百零〇]+)[章节部篇卷]")

FORBIDDEN_MARKS = [
    "待核校", "待复核", "初译", "核查中", "进行中", "占位", "待补",
    "详见原文", "注释略", "内容见原文", "PDF第", "批次", "翻译中",
    "工作目录", "TODO", "FIXME", "待定", "原文可回溯", "覆盖台账", "工作稿",
]

# 收紧寒暄前缀：不误杀正常正文如“这是史料。”
AI_PREAMBLE_RE = re.compile(
    r"^(以下是(?:为您|翻译|校对)|好的，(?:为您|我来|以下是)|为您(?:翻译|整理|校对)|翻译如下|校对如下|您好，您提供的)",
    re.MULTILINE,
)

TRANSLATIONESE = [
    "作为一个", "进行了一次", "进行了", "实施", "方面", "情况",
    "的时候", "的存在", "性化", "化地", "被称之为", "被认为是",
    "具有重要意义的", "起到了一定的", "有着", "拥有着",
]

WHITELIST_CYR = {
    "бис", "пр", "стр", "см", "сн", "мод", "кр", "крб", "уз", "мм",
    "млн", "тыс", "гг", "нм", "л", "т", "оп", "д", "ф",
}

WHITELIST_EN_IN_RU = {
    "nato", "ussr", "isbn", "issn", "http", "https", "www", "com", "org", "net",
    "assets", "images", "jpeg", "jpg", "png", "svg", "pdf", "md", "docx", "html",
    "page", "fig", "table", "vol", "part", "edition", "press", "london", "york",
    "washington", "moscow", "berlin", "paris",
}


# ---------------------------------------------------------------- 基础工具

def strip_fenced_code_preserve_lines(text: str) -> str:
    out = []
    in_fence = False
    fence_char = ""
    for ln in text.splitlines():
        s = ln.strip()
        mf = re.match(r"^(`{3,}|~{3,})", s)
        if mf:
            if not in_fence:
                in_fence = True
                fence_char = mf.group(1)[0]
            elif s.startswith(fence_char * 3):
                in_fence = False
            out.append("")
            continue
        out.append("" if in_fence else ln)
    return "\n".join(out)


def mask_inline_code(text: str) -> str:
    return re.sub(r"`[^`\n]+`", " ", text)


def mask_latex_math(text: str) -> str:
    t = re.sub(r"\$\$.*?\$\$", " ", text, flags=re.S)
    t = re.sub(r"(?<!\\)\$[^$\n]+(?<!\\)\$", " ", t)
    return t


def strip_translator_notes_for_number_diff(text: str) -> str:
    """剥离译者新增的脚注定义块、行内脚注标记及正文短译注，避免污染双语数字集合差。"""
    # 1. 先移除独立的 [^译N]: 定义块（含缩进续行）
    out_lines = []
    skipping_tnote = False
    for ln in text.splitlines():
        if re.match(r"^[ \t]{0,3}\[\^译\d+\]:", ln):
            skipping_tnote = True
            continue
        if skipping_tnote:
            if ln.strip() == "" or ln.startswith(("    ", "\t")):
                if ln.strip() == "":
                    skipping_tnote = False
                continue
            skipping_tnote = False
        out_lines.append(ln)
    t = "\n".join(out_lines)
    # 2. 再移除行内 [^译N] 与 〔译注：...〕
    t = re.sub(r"\[\^译\d+\]", "", t)
    t = re.sub(r"〔译注[：:][^〕]*〕", "", t)
    return t


def _cn_num_to_int(s: str) -> int | None:
    if not s:
        return None
    if s in CN_DIGITS:
        return CN_DIGITS[s]
    total = 0
    num = 0
    for ch in s:
        if ch in CN_DIGITS:
            num = CN_DIGITS[ch]
        elif ch == "十":
            total += (num if num else 1) * 10
            num = 0
        elif ch == "百":
            total += (num if num else 1) * 100
            num = 0
        else:
            return None
    total += num
    return total if total > 0 else None


def numbers(text: str, decimal: str = "auto", is_target: bool = False) -> tuple[Counter, list[str]]:
    """归一化各国小数、分组写法及中文「第X章/节」序数，返回 (Counter, 歧义数字列表)。"""
    clean = mask_inline_code(strip_fenced_code_preserve_lines(text))
    if is_target:
        clean = strip_translator_notes_for_number_diff(clean)

    out = Counter()
    ambiguous: list[str] = []

    if is_target:
        for m_cn in CN_ORDINAL_RE.finditer(clean):
            val = _cn_num_to_int(m_cn.group(1))
            if val is not None:
                out[str(val)] += 1

    for match in NUM_RE.finditer(clean):
        raw_tok = match.group()
        token = re.sub(r"[\s_]", "", raw_tok).replace("−", "-").replace("％", "%")
        suffix = token[-1] if token[-1] in "%‰" else ""
        value = token.removesuffix(suffix)
        mantissa, exponent_mark, exponent = value.lower().partition("e")
        mode = decimal
        if mode == "auto":
            if "." in mantissa and "," in mantissa:
                mode = "comma" if mantissa.rfind(",") > mantissa.rfind(".") else "dot"
            elif re.fullmatch(r"[+-]?[1-9]\d{0,2},\d{3}", mantissa):
                ambiguous.append(raw_tok.strip())
                mode = "dot"
            elif "," in mantissa and not re.fullmatch(r"[+-]?[1-9]\d{0,2}(,\d{3})+", mantissa):
                mode = "comma"
            else:
                mode = "dot"
        point, separator = (",", ".") if mode == "comma" else (".", ",")
        integer, mark, fraction = mantissa.partition(point)
        if re.fullmatch(r"[+-]?\d{1,3}(?:" + re.escape(separator) + r"\d{3})+", integer):
            integer = integer.replace(separator, "")
        normalized = integer + ("." + fraction if mark else "")
        out[normalized + exponent_mark + exponent + suffix] += 1
    return out, sorted(set(ambiguous))[:10]


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in PARA_SPLIT_RE.split(text) if p.strip()]


def sentences(text: str) -> int:
    n = len(SENT_SPLIT_RE.findall(text))
    return max(n, len([ln for ln in text.splitlines() if ln.strip()]))


def find_chapter_files(root: Path, chapter: int | None) -> list[Path]:
    body = root / "正文"
    if not body.is_dir():
        return []
    files = sorted(body.glob("*.md"))
    if chapter is None:
        return files
    pat = re.compile(rf"^{chapter:02d}[ \t_]")
    return [f for f in files if pat.match(f.name)]


def find_source_file(root: Path, chapter_index: int) -> Path | None:
    for name in (f"source_ch{chapter_index:02d}.txt", f"source_ch{chapter_index:02d}.md"):
        p = root / "work" / name
        if p.is_file():
            return p
    return None


def load_glossary_file(path: Path) -> dict[str, str]:
    pairs: dict[str, str] = {}
    if not path.is_file():
        return pairs
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        src, tgt = cells[0], cells[1]
        if not src or not tgt or src in ("原文", "原文（主格）", "原名", "外文原名", "易混项", "---", ":---"):
            continue
        if set(src) <= set("-: "):
            continue
        pairs[src] = tgt
    return pairs


def load_glossary(root: Path) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for md in list(root.glob("*词汇表*.md")) + list(root.glob("*术语表*.md")):
        pairs.update(load_glossary_file(md))
    return pairs


def count_table_cols(row: str) -> int:
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return len(UNESCAPED_PIPE_RE.split(s))


# ---------------------------------------------------------------- 各项检查

def check_non_empty_and_coverage(src_text: str, tgt_text: str, require_source: bool) -> dict:
    problems = []
    rule_ids = []
    t_strip = tgt_text.strip()
    s_strip = src_text.strip()
    if not t_strip:
        problems.append("译稿为空或全空白")
        rule_ids.append("EMPTY_TARGET")
    if require_source and not s_strip:
        problems.append("开启强制双语核验但缺少有效底本原文")
        rule_ids.append("MISSING_REQUIRED_SOURCE")
    if s_strip and t_strip and len(s_strip) >= 80 and len(t_strip) < max(8, int(len(s_strip) * 0.05)):
        problems.append(f"译文疑似严重截断（原文 {len(s_strip)} 字 vs 译文 {len(t_strip)} 字）")
        rule_ids.append("TRUNCATED_TARGET")
    return {
        "name": "非空与覆盖率门禁",
        "verdict": "可判",
        "problems": problems,
        "rule_ids": rule_ids,
        "ok": not problems,
    }


def check_numbers(src_text: str, tgt_text: str, decimal: str = "auto") -> dict:
    a, amb_src = numbers(src_text, decimal, is_target=False)
    b, _ = numbers(tgt_text, "dot", is_target=True)
    only_src = {k: v for k, v in (a - b).items()}
    only_tgt = {k: v for k, v in (b - a).items()}
    return {
        "name": "数字集合差",
        "verdict": "可判",
        "source_unique": dict(sorted(only_src.items(), key=lambda x: -x[1])[:60]),
        "target_unique": dict(sorted(only_tgt.items(), key=lambda x: -x[1])[:60]),
        "ambiguous_source_numbers": amb_src,
        "count_source_unique": len(only_src),
        "count_target_unique": len(only_tgt),
        "ok": not only_src and not only_tgt,
        "rule_ids": [] if (not only_src and not only_tgt) else ["NUMBER_DIFF"],
        "note": "已自动剥离译者注（[^译n]/〔译注：...〕）并归一化中文第X章序数；仍须人工复核数值归属与对象。",
    }


def check_ratios(src_text: str, tgt_text: str) -> dict:
    sp, tp = len(paragraphs(src_text)), len(paragraphs(tgt_text))
    ss, ts = sentences(src_text), sentences(tgt_text)
    return {
        "name": "段落比 / 句数比",
        "verdict": "参考",
        "paragraph_ratio": round(tp / sp, 3) if sp else None,
        "sentence_ratio": round(ts / ss, 3) if ss else None,
        "source_paragraphs": sp, "target_paragraphs": tp,
        "source_sentences": ss, "target_sentences": ts,
    }


def check_brackets(tgt_text: str) -> dict:
    """真实栈式括号校验：同时拦截反序闭合（如 `）（`）、交叉嵌套与未闭合，精确报告行号。"""
    prose = mask_latex_math(mask_inline_code(strip_fenced_code_preserve_lines(tgt_text)))
    prose_clean = re.sub(r"!?\[[^\]]*\]\([^)]*\)", "", prose)
    prose_clean = re.sub(r"\[\^译?\d+\]", "", prose_clean)

    open_to_close = {"（": "）", "〔": "〕", "[": "]"}
    close_to_open = {v: k for k, v in open_to_close.items()}

    stack: list[tuple[str, int]] = []
    problems: list[str] = []

    for lineno, line in enumerate(prose_clean.splitlines(), 1):
        for ch in line:
            if ch in open_to_close:
                stack.append((ch, lineno))
            elif ch in close_to_open:
                if not stack:
                    problems.append(f"第{lineno}行出现孤立/反序右括号 `{ch}`")
                elif stack[-1][0] != close_to_open[ch]:
                    op_ch, op_ln = stack[-1]
                    problems.append(f"第{lineno}行括号交叉错配：第{op_ln}行开启 `{op_ch}` 却遇到 `{ch}`")
                    # 尝试同步弹出防连锁雪崩
                    if any(item[0] == close_to_open[ch] for item in stack):
                        while stack and stack[-1][0] != close_to_open[ch]:
                            stack.pop()
                        if stack:
                            stack.pop()
                else:
                    stack.pop()

    for op_ch, op_ln in stack[:10]:
        problems.append(f"第{op_ln}行左括号 `{op_ch}` 未闭合")

    return {
        "name": "四类括号栈式校验",
        "verdict": "可判",
        "problems": problems[:20],
        "samples": [],
        "rule_ids": [] if not problems else ["BRACKET_STACK_ERROR"],
        "ok": not problems,
    }


def check_notes(tgt_text: str) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    definitions = Counter(NOTE_DEF_RE.findall(prose))
    references = set(NOTE_REF_RE.findall(NOTE_DEF_RE.sub("", prose)))
    problems = []

    for label, ids in (
        ("引用缺少定义", references - definitions.keys()),
        ("定义缺少引用", definitions.keys() - references),
        ("定义重复", [note for note, count in definitions.items() if count > 1]),
    ):
        if ids:
            problems.append(f"脚注{label}：{sorted(ids)[:20]}")

    author_numbers = sorted({int(note) for note in definitions if not note.startswith("译")})
    translator_numbers = sorted({int(note[1:]) for note in definitions if note.startswith("译")})
    for label, nums in (("作者注", author_numbers), ("译者注", translator_numbers)):
        gaps = [(a + 1, b - 1) for a, b in zip(nums, nums[1:]) if b > a + 1]
        if gaps:
            problems.append(f"{label}编号跳号，缺失区间：{gaps[:20]}")

    return {
        "name": "脚注编号",
        "verdict": "可判",
        "author_notes": len(author_numbers),
        "translator_notes": len(translator_numbers),
        "problems": problems,
        "rule_ids": [] if not problems else ["FOOTNOTE_ERROR"],
        "ok": not problems,
    }


def check_same_as_above(tgt_text: str) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    hits = SAME_AS_ABOVE_RE.findall(prose)
    lines = [ln.strip()[:100] for ln in prose.splitlines() if SAME_AS_ABOVE_RE.search(ln)]
    return {
        "name": "「同上」类回指",
        "verdict": "参考",
        "count": len(hits),
        "samples": lines[:10],
        "ok": not hits,
    }


def check_glossary(tgt_text: str, pairs: dict[str, str], src_text: str = "") -> dict:
    missing_required = []
    unused = []
    src_lower = src_text.lower() if src_text else ""

    for src, tgt in pairs.items():
        if not tgt:
            continue
        if src_text:
            if src.lower() in src_lower and tgt not in tgt_text:
                missing_required.append({"source": src, "expected_target": tgt})
        else:
            if tgt not in tgt_text:
                unused.append({"source": src, "target": tgt})

    if src_text and pairs:
        return {
            "name": "双语术语一致性",
            "verdict": "可判",
            "glossary_entries": len(pairs),
            "missing_required": missing_required[:40],
            "count_missing": len(missing_required),
            "rule_ids": [] if not missing_required else ["GLOSSARY_DRIFT"],
            "ok": not missing_required,
        }

    return {
        "name": "专名与词汇表一致性",
        "verdict": "参考",
        "glossary_entries": len(pairs),
        "count_unused": len(unused),
        "rule_ids": [],
        "ok": None,
    }


def check_forbidden(tgt_text: str) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    found: dict[str, int] = {}
    rule_ids: list[str] = []
    for mark in FORBIDDEN_MARKS:
        n = prose.count(mark)
        if n:
            found[mark] = n
    html_comm = len(re.findall(r"<!--.*?-->", prose, flags=re.S))
    if html_comm:
        found["HTML注释<!-- -->"] = html_comm
    ai_pre = len(AI_PREAMBLE_RE.findall(prose))
    if ai_pre:
        found["AI寒暄前缀"] = ai_pre
        rule_ids.append("AI_PREAMBLE")
    boxes = prose.count("□")
    if boxes:
        found["破损占位符□"] = boxes
    if found and "FORBIDDEN_TRACE" not in rule_ids:
        rule_ids.append("FORBIDDEN_TRACE")

    return {
        "name": "内部痕迹与AI寒暄残留",
        "verdict": "可判",
        "found": found,
        "rule_ids": rule_ids,
        "ok": not found,
    }


def check_translationese(tgt_text: str) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    found = {}
    for w in TRANSLATIONESE:
        n = prose.count(w)
        if n:
            found[w] = n
    jinxing = len(re.findall(r"进行(?:了)?(?:分析|研究|设计|建造|试验|改造|评估|测试|处理)", prose))
    if jinxing:
        found["进行(了)+双音动词"] = jinxing
    fillers = len(re.findall(r"(值得一提的是|值得注意的是|不容忽视的是|毫无疑问|毋庸置疑)", prose))
    if fillers:
        found["AI填充套话"] = fillers
    return {
        "name": "翻译腔与AI腔密度",
        "verdict": "参考（须人工裁决）",
        "found": dict(sorted(found.items(), key=lambda x: -x[1])),
    }


def check_ocr_and_delivery_gate(
    chapter_file: Path,
    tgt_text: str,
    assets_base: Path | None = None,
    src_lang: str = "auto",
) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    lines = prose.splitlines()
    issues: list[str] = []
    rule_ids: list[str] = []
    details: dict = {}

    # 1. 竖排纯数字 OCR 栈 (>=5行)
    num_stack_pat = re.compile(r'^[\d\.,½¼¾\-—–"\'”″′\*%]+$')
    cur, stacks = 0, 0
    for ln in lines:
        if num_stack_pat.match(ln.strip()):
            cur += 1
        else:
            if cur >= 5:
                stacks += 1
            cur = 0
    if cur >= 5:
        stacks += 1
    if stacks:
        issues.append(f"竖排数字/坐标轴OCR栈×{stacks}")
        rule_ids.append("OCR_NUM_STACK")

    # 2. 裸页眉/页码
    bare_hdrs = re.findall(
        r"(?m)^(?:第\s*\d+\s*页|page\s+\d+|717231[^\n]*|\d{1,3}\s+[\u4e00-\u9fff]{2,12})$",
        prose,
        re.I,
    )
    if bare_hdrs:
        issues.append(f"裸页眉/页码残留×{len(bare_hdrs)}")
        rule_ids.append("BARE_PAGE_HEADER")

    orphan_pages = []
    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith(("|", "#", "![", ">", "-", "*", "```")):
            continue
        if re.match(r"^\d{1,3}$", s) and int(s) >= 2:
            orphan_pages.append((idx, s))
    if orphan_pages and stacks == 0:
        issues.append(f"孤立物理页码行×{len(orphan_pages)}")
        rule_ids.append("ORPHAN_PAGE_NUM")
        details["orphan_pages"] = orphan_pages[:5]

    # 3. 异文 OCR 乱码（韩文音节，韩译中与 〔...〕 专名括注豁免）
    if src_lang != "ko":
        prose_no_gloss = re.sub(r"〔[^〕]+〕|（[^）]+）", "", prose)
        hangul = re.findall(r"[\uac00-\ud7af]+", prose_no_gloss)
        if hangul:
            issues.append(f"韩文OCR残码×{len(hangul)}")
            rule_ids.append("HANGUL_OCR_NOISE")

    # 4. Markdown 表格列数错位（支持转义 \|）
    bad_tbl = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("|") and s.endswith("|") and len(s) > 2:
            block = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].strip().endswith("|") and len(lines[i].strip()) > 2:
                block.append((i + 1, lines[i].strip()))
                i += 1
            expected = None
            for _, r in block[:3]:
                if re.match(r"^\|[\s:\-\|]+\|$", r):
                    expected = count_table_cols(r)
                    break
            if expected is None:
                expected = count_table_cols(block[0][1])
            for ln_no, r in block:
                if count_table_cols(r) != expected:
                    bad_tbl.append(ln_no)
        else:
            i += 1
    if bad_tbl:
        issues.append(f"表格列数错位×{len(bad_tbl)}")
        rule_ids.append("TABLE_COL_MISMATCH")
        details["bad_table_lines"] = bad_tbl[:10]

    # 5. 图片资产断链/碎裂小图
    base = assets_base or chapter_file.parent
    imgs = re.findall(r"!\[(.*?)\]\(([^)]+)\)", prose)
    missing_imgs, tiny_imgs = 0, 0
    for _, rel in imgs:
        if rel.startswith(("http://", "https://")):
            continue
        img_p = (base / rel).resolve()
        if not img_p.exists():
            missing_imgs += 1
        elif img_p.stat().st_size < 3000:
            tiny_imgs += 1
    if missing_imgs:
        issues.append(f"图片断链×{missing_imgs}")
        rule_ids.append("MISSING_IMAGE")
    if tiny_imgs:
        issues.append(f"疑似碎裂小图(<3KB)×{tiny_imgs}")
        rule_ids.append("TINY_IMAGE")

    # 6. PUA 私用区乱码与全角嵌套括号
    pua_chars = re.findall(r"[\ue000-\uf8ff]", prose)
    if pua_chars:
        issues.append(f"PUA私用区乱码×{len(pua_chars)}")
        rule_ids.append("PUA_GARBAGE")

    nested_parens = re.findall(r"（[^（）]*（[^（）]*）[^（）]*）", prose)
    if nested_parens:
        issues.append(f"全角中文恶性嵌套括号×{len(nested_parens)}")
        rule_ids.append("NESTED_FULLWIDTH_PAREN")

    # 7. 相邻重复长行 & 页码伪标题
    dup_adj = sum(
        1 for k in range(1, len(lines))
        if len(lines[k].strip()) > 25 and lines[k].strip() == lines[k - 1].strip()
    )
    if dup_adj:
        issues.append(f"相邻重复长行×{dup_adj}")
        rule_ids.append("DUPLICATE_ADJ_LINE")

    meta_page_hdr = [
        idx for idx, ln in enumerate(lines, 1)
        if re.match(r"^#+\s*(?:第\d+页|续（第\d+页）)", ln.strip())
    ]
    if meta_page_hdr:
        issues.append(f"页码伪标题×{len(meta_page_hdr)}")
        rule_ids.append("META_PAGE_HEADING")

    # 8. 俄译中专属：西里尔未译残词 & 英文裸词渗漏
    if src_lang == "ru":
        cyr_leaks = []
        en_leaks = []
        for idx, ln in enumerate(lines, 1):
            if ln.strip().startswith("![") or "http" in ln or "ISBN" in ln or "www." in ln:
                continue
            l_clean = mask_inline_code(re.sub(r"〔[^〕]+〕|（[^）]+）", "", ln))
            ctoks = [t for t in re.findall(r"[А-ЯЁ]?[а-яё]{3,}", l_clean) if t.lower() not in WHITELIST_CYR]
            if ctoks:
                cyr_leaks.append((idx, ctoks[:4]))
            etoks = [
                w for w in re.findall(r"(?<=[\u4e00-\u9fff\s])([a-z]{5,})(?=[\u4e00-\u9fff\s，。；])", l_clean)
                if w not in WHITELIST_EN_IN_RU
            ]
            if etoks:
                en_leaks.append((idx, etoks[:4]))
        if cyr_leaks:
            issues.append(f"未译西里尔残词行×{len(cyr_leaks)}")
            rule_ids.append("CYRILLIC_LEAK")
            details["cyrillic_leaks"] = cyr_leaks[:5]
        if en_leaks:
            issues.append(f"俄译中英文裸词渗漏行×{len(en_leaks)}")
            rule_ids.append("EN_LEAK_IN_RU")
            details["en_leaks_in_ru"] = en_leaks[:5]

    return {
        "name": "OCR噪音、版面与交付硬门禁",
        "verdict": "可判",
        "found": issues,
        "rule_ids": rule_ids,
        "details": details,
        "ok": not issues,
    }


# ---------------------------------------------------------------- 主流程

def run_one(
    target_file: Path,
    source_file: Path | None,
    glossary: dict[str, str],
    decimal: str = "auto",
    assets_base: Path | None = None,
    src_lang: str = "auto",
    require_source: bool = False,
    display_name: str | None = None,
) -> dict:
    tgt_text = target_file.read_text(encoding="utf-8", errors="replace")
    src_text = source_file.read_text(encoding="utf-8", errors="replace") if (source_file and source_file.is_file()) else ""

    result = {
        "chapter_file": display_name or target_file.name,
        "source_file": str(source_file) if (source_file and source_file.is_file()) else None,
        "has_source": bool(src_text.strip()),
        "target_chars": len(tgt_text),
        "source_chars": len(src_text),
    }

    result["coverage"] = check_non_empty_and_coverage(src_text, tgt_text, require_source)

    if src_text.strip():
        result["numbers"] = check_numbers(src_text, tgt_text, decimal)
        result["numbers"]["source_decimal"] = decimal
        result["ratios"] = check_ratios(src_text, tgt_text)
    else:
        result["numbers"] = {"name": "数字集合差", "verdict": "无法执行——缺原文", "ok": None, "rule_ids": []}
        result["ratios"] = {"name": "段落比 / 句数比", "verdict": "无法执行——缺原文"}

    result["brackets"] = check_brackets(tgt_text)
    result["notes"] = check_notes(tgt_text)
    result["same_as_above"] = check_same_as_above(tgt_text)
    result["glossary"] = check_glossary(tgt_text, glossary, src_text)
    result["forbidden"] = check_forbidden(tgt_text)
    result["ocr_assets"] = check_ocr_and_delivery_gate(target_file, tgt_text, assets_base, src_lang)
    result["translationese"] = check_translationese(tgt_text)

    fired_rules: list[str] = []
    for k in ("coverage", "numbers", "brackets", "notes", "glossary", "forbidden", "ocr_assets"):
        if result[k].get("ok") is False:
            fired_rules.extend(result[k].get("rule_ids", []))
    result["fired_rule_ids"] = sorted(set(fired_rules))
    return result


def print_report(res: dict) -> None:
    print("\n" + "-" * 62)
    print(f" {res['chapter_file']}")
    print(f" 原文：{res['source_file'] or '（未提供原文对照）'}")
    print(f" 字数：原文 {res['source_chars']:,} / 译文 {res['target_chars']:,}")
    print("-" * 62)

    cov = res["coverage"]
    if not cov["ok"]:
        print(f"[!!] 覆盖率门禁：{'; '.join(cov['problems'])}")

    n = res["numbers"]
    if n.get("ok") is None:
        print(f"[--] {n['name']}：{n['verdict']}")
    elif n["ok"]:
        print("[OK] 数字计数一致（仍须核对归属与单位）")
    else:
        print("[!!] 数字集合差不为零：")
        if n["source_unique"]:
            print("     原文多出现：" + ", ".join(f"{k}×{v}" for k, v in list(n["source_unique"].items())[:10]))
        if n["target_unique"]:
            print("     译文多出现：" + ", ".join(f"{k}×{v}" for k, v in list(n["target_unique"].items())[:10]))
    if n.get("ambiguous_source_numbers"):
        print(f"[??] 存在千分位/小数点歧义数字（建议传 --decimal comma|dot）：{n['ambiguous_source_numbers']}")

    b = res["brackets"]
    print(f"{'[OK]' if b['ok'] else '[!!]'} 括号：" + ("栈式配对正常" if b["ok"] else "；".join(b["problems"][:5])))

    nt = res["notes"]
    print(f"{'[OK]' if nt['ok'] else '[!!]'} 脚注：作者注 {nt['author_notes']} / 译者注 {nt['translator_notes']}" +
          ("" if nt["ok"] else " -> " + "；".join(nt["problems"])))

    g = res["glossary"]
    if g.get("ok") is False:
        print(f"[!!] 双语术语漂移 {g['count_missing']} 处：" +
              ", ".join(f"{x['source']}→应译「{x['expected_target']}」" for x in g["missing_required"][:6]))
    elif g.get("ok") is True:
        print(f"[OK] 双语术语一致（词汇表 {g['glossary_entries']} 条）")

    f = res["forbidden"]
    print(f"{'[OK]' if f['ok'] else '[!!]'} 内部痕迹/AI寒暄：" +
          ("无残留" if f["ok"] else ", ".join(f"{k}×{v}" for k, v in f["found"].items())))

    oa = res["ocr_assets"]
    print(f"{'[OK]' if oa['ok'] else '[!!]'} OCR/版面/交付门禁：" +
          ("通过" if oa["ok"] else "；".join(oa["found"])))

    if res["fired_rule_ids"]:
        print(f" 命中规则ID: {', '.join(res['fired_rule_ids'])}")


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 严肃社科统一硬核查与交付门禁 (v2.5)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--root", help="项目根目录（检查 正文/*.md）")
    mode.add_argument("--file", help="单文件模式：直接检查指定 Markdown 译稿")
    ap.add_argument("--source", default=None, help="单文件模式下的底本原文路径（可选）")
    ap.add_argument("--require-source", action="store_true", help="强制要求有效底本原文，缺底本即判失败")
    ap.add_argument("--glossary", default=None, help="单文件模式下的词汇表 .md 路径（可选）")
    ap.add_argument("--assets-base", default=None, help="图片资产相对路径解析基目录")
    ap.add_argument("--chapter", type=int, default=None, help="项目模式下只查第 N 章")
    ap.add_argument("--decimal", choices=("auto", "comma", "dot"), default="auto", help="原文小数点惯例")
    ap.add_argument("--lang", default="auto", help="源语种（如 ru/en/de/ko/auto）")
    ap.add_argument("--json", nargs="?", const="__DEFAULT__", default=None, help="输出 JSON 报告（可选路径）")
    args = ap.parse_args()

    results: list[dict] = []
    default_json_out: Path | None = None

    if args.file:
        target_f = Path(args.file).expanduser().resolve()
        if not target_f.is_file():
            print(f"[ERR] 找不到译稿文件：{target_f}")
            return 1
        src_f = Path(args.source).expanduser().resolve() if args.source else None
        glossary = load_glossary_file(Path(args.glossary).expanduser().resolve()) if args.glossary else {}
        abase = Path(args.assets_base).expanduser().resolve() if args.assets_base else target_f.parent
        res = run_one(target_f, src_f, glossary, args.decimal, abase, args.lang, args.require_source)
        results.append(res)
        print_report(res)
        default_json_out = target_f.with_suffix(".check.json")
    else:
        root = Path(args.root).expanduser().resolve()
        files = find_chapter_files(root, args.chapter)
        if not files:
            print(f"[ERR] 正文目录下未找到章文件：{root / '正文'}")
            return 1
        glossary = load_glossary(root)
        abase = Path(args.assets_base).expanduser().resolve() if args.assets_base else None
        for f in files:
            m = re.match(r"^(\d{2,})[ \t_]", f.name)
            idx = int(m.group(1)) if m else None
            sp = find_source_file(root, idx) if idx is not None else None
            res = run_one(
                f, sp, glossary, args.decimal, abase or f.parent, args.lang, args.require_source,
                display_name=str(f.relative_to(root)),
            )
            results.append(res)
            print_report(res)
        default_json_out = root / "校核记录" / "_脚本核查结果.json"

    all_fired = [(r["chapter_file"], r["fired_rule_ids"]) for r in results if r["fired_rule_ids"]]
    print("\n" + "=" * 62)
    if all_fired:
        print(" [FAIL] 发现确定性硬伤：")
        for fn, rids in all_fired:
            print(f"   · {fn} → {', '.join(rids)}")
    else:
        print(" [PASS] 脚本确定性门禁全部通过（仍须人工完成限定语与精校裁决）")

    if args.json:
        out_p = default_json_out if args.json == "__DEFAULT__" else Path(args.json).expanduser().resolve()
        if out_p:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f" JSON 报告：{out_p}")
    print("=" * 62)
    return 3 if all_fired else 0


if __name__ == "__main__":
    raise SystemExit(main())
