#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
check.py — shenhai 统一硬核查与交付门禁（v2.3）

合并了原 S6a 双语硬核查与九项终稿交付门禁，并新增严肃工程架构辅轨校验。
本脚本只抓确定性硬伤并列出可疑处，不下「译文合格」结论（脚本通过 ≠ 译文合格）。

支持两种调用模式：
  1. 项目目录模式（按章检查，向后兼容）：
     python scripts/check.py --root "<项目目录>" [--chapter N] [--decimal auto|comma|dot] [--lang auto|ru|en|de|...] [--profile social|engineering] [--json]
  2. 单文件门禁模式（直接检查成书终稿或单篇译文）：
     python scripts/check.py --file "<译稿.md>" [--source "<底本.md|txt>"] [--glossary "<词汇表.md>"] [--assets-base "<资产目录>"] [--decimal auto|comma|dot] [--lang auto|ru|en|de|...] [--profile social|engineering] [--json "<报告.json>"]

退出码：0 无硬伤 / 3 存在硬伤或可疑项需处理 / 1 参数或文件错误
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

BRACKET_PAIRS = {
    "圆括号（）：原书圆括号或专名外文括注（国标社科体例）": ("（", "）"),
    "六角括号〔〕：译者补入说明/备选简称/防混淆选用": ("〔", "〕"),
    "半角方括号[]：作者原注、引文插注、校勘标记": ("[", "]"),
}

FORBIDDEN_MARKS = [
    "待核校", "待复核", "初译", "核查中", "进行中", "占位", "待补",
    "详见原文", "注释略", "内容见原文", "PDF第", "批次", "翻译中",
    "工作目录", "TODO", "FIXME", "待定", "原文可回溯", "覆盖台账", "工作稿",
]

AI_PREAMBLE_RE = re.compile(
    r"^(以下是|好的，|为您|这是翻译|翻译如下|校对如下|您好，您提供的)",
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
    "washington", "moscow", "berlin", "paris", "radar", "sonar", "class", "type",
    "mark", "block", "mod", "navy", "fleet", "force", "system", "systems",
}


# ---------------------------------------------------------------- 代码块/公式剥离与基础工具

def strip_fenced_code_preserve_lines(text: str) -> str:
    """用空行替换围栏代码块内容，保持行号一致，避免误报代码内数字/括号/表格符。"""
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


CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_ORDINAL_RE = re.compile(r"第([一二三四五六七八九十百零〇]+)[章节部篇卷]")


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


def numbers(text: str, decimal: str = "auto") -> Counter:
    """归一化各国小数、分组写法及中文「第X章/节」序数，不四舍五入、不丢尾零。"""
    clean = mask_inline_code(strip_fenced_code_preserve_lines(text))
    out = Counter()
    for m_cn in CN_ORDINAL_RE.finditer(clean):
        val = _cn_num_to_int(m_cn.group(1))
        if val is not None:
            out[str(val)] += 1
    for match in NUM_RE.finditer(clean):
        token = re.sub(r"[\s_]", "", match.group()).replace("−", "-").replace("％", "%")
        suffix = token[-1] if token[-1] in "%‰" else ""
        value = token.removesuffix(suffix)
        mantissa, exponent_mark, exponent = value.lower().partition("e")
        mode = decimal
        if mode == "auto":
            if "." in mantissa and "," in mantissa:
                mode = "comma" if mantissa.rfind(",") > mantissa.rfind(".") else "dot"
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
    return out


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
        if not src or not tgt or src in ("原文", "原名", "外文原名", "---", ":---"):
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

def check_numbers(src_text: str, tgt_text: str, decimal: str = "auto") -> dict:
    a, b = numbers(src_text, decimal), numbers(tgt_text, "dot")
    only_src = {k: v for k, v in (a - b).items()}
    only_tgt = {k: v for k, v in (b - a).items()}
    return {
        "name": "数字集合差",
        "verdict": "可判",
        "source_unique": dict(sorted(only_src.items(), key=lambda x: -x[1])[:60]),
        "target_unique": dict(sorted(only_tgt.items(), key=lambda x: -x[1])[:60]),
        "count_source_unique": len(only_src),
        "count_target_unique": len(only_tgt),
        "ok": not only_src and not only_tgt,
        "note": "差值不为零≠必然漏译：跨语言表达差异可能导致次数不同；重点排查对面完全为 0 次的数字。",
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
        "note": "段落比显著小于 1 提示整段脱漏。",
    }


def check_brackets(tgt_text: str) -> dict:
    # 排除围栏代码块、行内代码、LaTeX 公式及 Markdown 链接中的方括号
    prose = mask_latex_math(mask_inline_code(strip_fenced_code_preserve_lines(tgt_text)))
    prose_no_links = re.sub(r"!?\[[^\]]*\]\([^)]*\)", "", prose)
    out = {}
    problems = []
    for label, (op, cl) in BRACKET_PAIRS.items():
        sample_text = prose_no_links if op == "[" else prose
        n_op = sample_text.count(op)
        n_cl = sample_text.count(cl)
        out[label] = {"open": n_op, "close": n_cl, "balanced": n_op == n_cl}
        if n_op != n_cl:
            problems.append(f"{label}：{op}×{n_op} / {cl}×{n_cl} 不配对")
    return {
        "name": "四类括号配对核验",
        "verdict": "可判",
        "detail": out,
        "problems": problems,
        "samples": [],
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
        "ok": not problems,
    }


def check_same_as_above(tgt_text: str) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    hits = SAME_AS_ABOVE_RE.findall(prose)
    lines = [ln.strip()[:100] for ln in prose.splitlines() if SAME_AS_ABOVE_RE.search(ln)]
    return {
        "name": "「同上」类回指",
        "verdict": "可判",
        "count": len(hits),
        "samples": lines[:10],
        "ok": not hits,
        "note": "正式稿出处一律写全，不留 Ibid./同上。",
    }


def check_glossary(tgt_text: str, pairs: dict[str, str], src_text: str = "") -> dict:
    """若提供原文，则执行真·双语术语一致校验：原文命中词条但译文缺失规定译名即判硬伤。"""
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
            "count_unused": 0,
            "ok": not missing_required,
            "note": "原文出现词汇表词条时，译文须采用既定译名。",
        }

    return {
        "name": "专名与词汇表一致性",
        "verdict": "参考",
        "glossary_entries": len(pairs),
        "entries_not_found_in_chapter": unused[:40],
        "count_unused": len(unused),
        "ok": None,
        "note": "未提供原文对照，仅统计全书词汇表在本段未出现条数。",
    }


def check_forbidden(tgt_text: str) -> dict:
    prose = strip_fenced_code_preserve_lines(tgt_text)
    found: dict[str, int] = {}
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
    boxes = prose.count("□")
    if boxes:
        found["破损占位符□"] = boxes

    return {
        "name": "内部痕迹与AI寒暄残留",
        "verdict": "可判",
        "found": found,
        "ok": not found,
        "note": "正式稿不得含施工期标记、HTML注释、AI开场寒暄或破损占位符。",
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
        "note": "命中不等于错误，须逐处看中文作者会不会这么写。",
    }


def check_ocr_and_delivery_gate(
    chapter_file: Path,
    tgt_text: str,
    assets_base: Path | None = None,
    src_lang: str = "auto",
) -> dict:
    """整合 OCR 噪音 + 图表资产 + 九项交付硬门禁（跳过代码块防误报）。"""
    prose = strip_fenced_code_preserve_lines(tgt_text)
    lines = prose.splitlines()
    issues: list[str] = []
    details: dict = {}

    # 1. 竖排纯数字/同上符坍缩栈 (>=5行)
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

    # 2. 裸页码/页眉/印务码/孤立页码行/句尾粘连页码
    bare_hdrs = re.findall(
        r"(?m)^(?:第\s*\d+\s*页|page\s+\d+|717231[^\n]*|\d{1,3}\s+[\u4e00-\u9fff]{2,12})$",
        prose,
        re.I,
    )
    if bare_hdrs:
        issues.append(f"裸页眉/页码残留×{len(bare_hdrs)}")

    orphan_pages = []
    glued_pages = []
    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith(("|", "#", "![", ">", "-", "*", "```")):
            continue
        if re.match(r"^\d{1,3}$", s) and int(s) >= 2:
            orphan_pages.append((idx, s))
        elif re.search(r"[\u4e00-\u9fff——]\d{2,3}$", s) and not re.search(r"(?:18|19|20)\d{2}$", s):
            glued_pages.append((idx, s[-24:]))
    if orphan_pages and stacks == 0:
        issues.append(f"孤立物理页码行×{len(orphan_pages)}")
        details["orphan_pages"] = orphan_pages[:5]
    if len(glued_pages) > 5:
        issues.append(f"句尾粘连页码×{len(glued_pages)}")
        details["glued_pages"] = glued_pages[:5]

    # 3. 异文 OCR 乱码（韩文音节，韩译中豁免）
    if src_lang != "ko":
        hangul = re.findall(r"[\uac00-\ud7af]+", prose)
        if hangul:
            issues.append(f"韩文OCR残码×{len(hangul)}")

    # 4. Markdown 表格列数错位（支持转义 \|，跳过代码块）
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
        details["bad_table_lines"] = bad_tbl[:10]

    # 5. 图片资产断链、碎裂小图、重复假图注率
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
    if tiny_imgs:
        issues.append(f"疑似碎裂小图(<3KB)×{tiny_imgs}")
    if len(imgs) >= 10:
        cap_counts = Counter(c for c, _ in imgs)
        dup_ratio = cap_counts.most_common(1)[0][1] / len(imgs)
        if dup_ratio >= 0.25:
            issues.append(f"重复假图注率过高({dup_ratio:.0%})")

    # 6. PUA 私用区乱码与恶性嵌套全角括号
    pua_chars = re.findall(r"[\ue000-\uf8ff]", prose)
    if pua_chars:
        issues.append(f"PUA私用区乱码×{len(pua_chars)}")

    nested_parens = re.findall(r"（[^（）]*（[^（）]*）[^（）]*）", prose)
    if nested_parens:
        issues.append(f"全角中文恶性嵌套括号×{len(nested_parens)}")

    # 7. 相邻重复长行 & 伪页码标题
    dup_adj = sum(
        1 for k in range(1, len(lines))
        if len(lines[k].strip()) > 25 and lines[k].strip() == lines[k - 1].strip()
    )
    if dup_adj:
        issues.append(f"相邻重复长行×{dup_adj}")

    meta_page_hdr = [
        idx for idx, ln in enumerate(lines, 1)
        if re.match(r"^#+\s*(?:第\d+页|续（第\d+页）)", ln.strip())
    ]
    if meta_page_hdr:
        issues.append(f"页码伪标题×{len(meta_page_hdr)}")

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
            details["cyrillic_leaks"] = cyr_leaks[:5]
        if en_leaks:
            issues.append(f"俄译中英文裸词渗漏行×{len(en_leaks)}")
            details["en_leaks_in_ru"] = en_leaks[:5]

    # 9. 超长文字墙（仅记录参考，不作为硬阻断）
    giant_paras = [idx for idx, ln in enumerate(lines, 1) if len(ln) > 1200 and not ln.strip().startswith("|")]
    if giant_paras:
        details["giant_paras_gt1200"] = giant_paras[:5]

    return {
        "name": "OCR噪音、版面与交付硬门禁",
        "verdict": "可判",
        "found": issues,
        "details": details,
        "ok": not issues,
        "note": "严禁保留OCR竖排栈、裸页眉/孤立页码、错列表格、PUA乱码、嵌套括号、相邻重复行与断图。",
    }


def check_engineering_guards(src_text: str, tgt_text: str) -> dict:
    """严肃工程架构辅轨专属硬门禁：代码块闭合、行间公式闭合、公式 \\tag{N} 守恒。"""
    problems: list[str] = []

    # 1. 围栏代码块闭合
    in_fence = False
    fence_char = ""
    fence_count = 0
    for ln in tgt_text.splitlines():
        s = ln.strip()
        mf = re.match(r"^(`{3,}|~{3,})", s)
        if mf:
            if not in_fence:
                in_fence = True
                fence_char = mf.group(1)[0]
                fence_count += 1
            elif s.startswith(fence_char * 3):
                in_fence = False
    if in_fence:
        problems.append("围栏代码块未闭合（``` 或 ~~~ 奇数个）")

    # 2. 行间公式 $$ 闭合（代码块之外）
    no_code = strip_fenced_code_preserve_lines(tgt_text)
    dd_count = len(re.findall(r"(?<!\\)\$\$", no_code))
    if dd_count % 2 != 0:
        problems.append(f"行间公式 $$ 未成对闭合（共 {dd_count} 个）")

    # 3. 对照原文校验公式 \tag{N} 与定位标记 [[PXXXX]] 守恒
    if src_text:
        src_no_code = strip_fenced_code_preserve_lines(src_text)
        src_tags = Counter(re.findall(r"\\tag\{([^}]+)\}", src_no_code))
        tgt_tags = Counter(re.findall(r"\\tag\{([^}]+)\}", no_code))
        if src_tags != tgt_tags:
            missing = dict(src_tags - tgt_tags)
            extra = dict(tgt_tags - src_tags)
            problems.append(f"公式标签 \\tag 不一致（缺失={missing}, 多出={extra}）")

        src_anchors = re.findall(r"^\[\[P\d+\]\]$", src_no_code, re.M)
        if src_anchors:
            tgt_anchors = re.findall(r"^\[\[P\d+\]\]$", no_code, re.M)
            if src_anchors != tgt_anchors:
                miss_a = sorted(set(src_anchors) - set(tgt_anchors))[:10]
                problems.append(f"段落锚点 [[PXXXX]] 不一致（缺失={miss_a}）")

    return {
        "name": "工程架构硬门禁（代码/公式/标签）",
        "verdict": "可判",
        "code_blocks": fence_count,
        "problems": problems,
        "ok": not problems,
        "note": "工程辅轨强制代码块、$$公式闭合与公式编号 1:1 守恒。",
    }


# ---------------------------------------------------------------- 主流程

def run_one(
    target_file: Path,
    source_file: Path | None,
    glossary: dict[str, str],
    decimal: str = "auto",
    assets_base: Path | None = None,
    src_lang: str = "auto",
    profile: str = "social",
    display_name: str | None = None,
) -> dict:
    tgt_text = target_file.read_text(encoding="utf-8", errors="replace")
    src_text = source_file.read_text(encoding="utf-8", errors="replace") if (source_file and source_file.is_file()) else ""

    result = {
        "chapter_file": display_name or target_file.name,
        "source_file": str(source_file) if (source_file and source_file.is_file()) else None,
        "has_source": bool(src_text),
        "profile": profile,
        "target_chars": len(tgt_text),
        "source_chars": len(src_text),
    }

    if src_text:
        result["numbers"] = check_numbers(src_text, tgt_text, decimal)
        result["numbers"]["source_decimal"] = decimal
        result["ratios"] = check_ratios(src_text, tgt_text)
    else:
        result["numbers"] = {"name": "数字集合差", "verdict": "无法执行——缺原文", "ok": None}
        result["ratios"] = {"name": "段落比 / 句数比", "verdict": "无法执行——缺原文"}

    result["brackets"] = check_brackets(tgt_text)
    result["notes"] = check_notes(tgt_text)
    result["same_as_above"] = check_same_as_above(tgt_text)
    result["glossary"] = check_glossary(tgt_text, glossary, src_text)
    result["forbidden"] = check_forbidden(tgt_text)
    result["ocr_assets"] = check_ocr_and_delivery_gate(target_file, tgt_text, assets_base, src_lang)
    if profile == "engineering":
        result["engineering"] = check_engineering_guards(src_text, tgt_text)
    result["translationese"] = check_translationese(tgt_text)
    return result


def collect_hard_fails(results: list[dict]) -> list[tuple[str, str]]:
    hard_fail = []
    for r in results:
        name = r["chapter_file"]
        if r["numbers"].get("ok") is False:
            hard_fail.append((name, "数字集合差"))
        if r["brackets"].get("ok") is False:
            hard_fail.append((name, "括号未配对"))
        if r["notes"].get("ok") is False:
            hard_fail.append((name, "脚注编号异常"))
        if r["glossary"].get("ok") is False:
            hard_fail.append((name, "双语术语漂移"))
        if r["forbidden"].get("ok") is False:
            hard_fail.append((name, "内部痕迹/AI寒暄残留"))
        if r.get("ocr_assets", {}).get("ok") is False:
            hard_fail.append((name, "OCR/版面/交付硬门禁未过"))
        if r.get("engineering", {}).get("ok") is False:
            hard_fail.append((name, "工程架构代码/公式门禁未过"))
    return hard_fail


def print_report(res: dict) -> None:
    print("\n" + "-" * 62)
    print(f" {res['chapter_file']}  [profile={res['profile']}]")
    print(f" 原文：{res['source_file'] or '（未提供原文对照）'}")
    print(f" 字数：原文 {res['source_chars']:,} / 译文 {res['target_chars']:,}")
    print("-" * 62)

    n = res["numbers"]
    if n.get("ok") is None:
        print(f"\n[--] {n['name']}：{n['verdict']}")
    elif n["ok"]:
        print("\n[OK] 数字计数一致（仍须核对归属与单位）")
    else:
        print("\n[!!] 数字集合差不为零：")
        if n["source_unique"]:
            print(f"     原文多出现（共 {n['count_source_unique']} 项）：" +
                  ", ".join(f"{k}×{v}" for k, v in list(n["source_unique"].items())[:10]))
        if n["target_unique"]:
            print(f"     译文多出现（共 {n['count_target_unique']} 项）：" +
                  ", ".join(f"{k}×{v}" for k, v in list(n["target_unique"].items())[:10]))

    b = res["brackets"]
    print(f"\n{'[OK]' if b['ok'] else '[!!]'} 括号：" + ("配对正常" if b["ok"] else "; ".join(b["problems"])))

    nt = res["notes"]
    print(f"{'[OK]' if nt['ok'] else '[!!]'} 脚注：作者注 {nt['author_notes']} / 译者注 {nt['translator_notes']}" +
          ("" if nt["ok"] else " -> " + "; ".join(nt["problems"])))

    g = res["glossary"]
    if g.get("ok") is False:
        print(f"[!!] 双语术语漂移 {g['count_missing']} 处：" +
              ", ".join(f"{x['source']}→应译「{x['expected_target']}」" for x in g["missing_required"][:6]))
    elif g.get("ok") is True:
        print(f"[OK] 双语术语一致（词汇表 {g['glossary_entries']} 条）")
    else:
        print(f"[..] 词汇表 {g['glossary_entries']} 条（未提供原文，未执行双语命中校验）")

    f = res["forbidden"]
    print(f"{'[OK]' if f['ok'] else '[!!]'} 内部痕迹/AI寒暄：" +
          ("无残留" if f["ok"] else ", ".join(f"{k}×{v}" for k, v in f["found"].items())))

    oa = res["ocr_assets"]
    print(f"{'[OK]' if oa['ok'] else '[!!]'} OCR/版面/交付门禁：" +
          ("通过" if oa["ok"] else "；".join(oa["found"])))

    if "engineering" in res:
        eng = res["engineering"]
        print(f"{'[OK]' if eng['ok'] else '[!!]'} 工程架构门禁：" +
              (f"通过（代码块 {eng['code_blocks']} 个）" if eng["ok"] else "；".join(eng["problems"])))

    t = res["translationese"]
    if t["found"]:
        print("[??] 翻译腔/AI腔高发词（参考）：" +
              ", ".join(f"{k}×{v}" for k, v in list(t["found"].items())[:8]))


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 统一硬核查与交付门禁 (v2.3)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--root", help="项目根目录（检查 正文/*.md）")
    mode.add_argument("--file", help="单文件模式：直接检查指定 Markdown 译稿")
    ap.add_argument("--source", default=None, help="单文件模式下的底本原文路径（可选）")
    ap.add_argument("--glossary", default=None, help="单文件模式下的词汇表 .md 路径（可选）")
    ap.add_argument("--assets-base", default=None, help="图片资产相对路径解析基目录（默认译稿所在目录）")
    ap.add_argument("--chapter", type=int, default=None, help="项目模式下只查第 N 章")
    ap.add_argument("--decimal", choices=("auto", "comma", "dot"), default="auto", help="原文小数点惯例")
    ap.add_argument("--lang", default="auto", help="源语种（如 ru/en/de/ko/auto）")
    ap.add_argument("--profile", choices=("social", "engineering"), default="social", help="核查轨道")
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
        res = run_one(target_f, src_f, glossary, args.decimal, abase, args.lang, args.profile)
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
                f, sp, glossary, args.decimal, abase or f.parent, args.lang, args.profile,
                display_name=str(f.relative_to(root)),
            )
            results.append(res)
            print_report(res)
        default_json_out = root / "校核记录" / "_脚本核查结果.json"

    hard_fail = collect_hard_fails(results)
    print("\n" + "=" * 62)
    if hard_fail:
        print(" [FAIL] 发现确定性硬伤，须处理：")
        for fn, why in hard_fail:
            print(f"   · {fn} → {why}")
    else:
        print(" [PASS] 脚本确定性门禁全部通过（仍须人工完成限定语与精校裁决）")

    if args.json:
        out_p = default_json_out if args.json == "__DEFAULT__" else Path(args.json).expanduser().resolve()
        if out_p:
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f" JSON 报告：{out_p}")
    print("=" * 62)
    return 3 if hard_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
