#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
clean.py — shenhai 确定性后处理清洗工具
安全修复机械噪音（严格跳过 Markdown 围栏代码块内部）：
  1. 替换常见 OCR/韩文私用区（PUA）书名号字符；
  2. 剥离独占一行的孤立物理页码（默认 >=2 且 <=9999，跳过表格/标题/列表/代码块）；
  3. 修复 Markdown 管道表格列数错位（保留转义竖线 \\|，不足补空列、超出合并末列）；
  4. 规整多余连续空行。

用法：
  python scripts/clean.py "<译稿.md>" --in-place
  python scripts/clean.py "<译稿.md>" --out "<清洗后.md>"
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PUA_REPLACEMENTS = {
    "\U000f0814": "《",
    "\U000f0815": "》",
    "\U000f0854": "《",
    "\U000f0855": "》",
}

UNESCAPED_PIPE_RE = re.compile(r"(?<!\\)\|")


def split_md_table_row(row: str) -> list[str]:
    """按未转义管道符切分 Markdown 表格行，保留单元格内 \\|。"""
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip() for c in UNESCAPED_PIPE_RE.split(s)]


def count_md_table_cols(row: str) -> int:
    return len(split_md_table_row(row))


def clean_markdown_text(
    text: str,
    strip_pua: bool = True,
    strip_orphan_pages: bool = True,
    fix_tables: bool = True,
) -> tuple[str, dict]:
    stats = {
        "pua_replaced": 0,
        "orphan_pages_removed": 0,
        "table_rows_fixed": 0,
    }

    text = re.sub(r"\r\n?", "\n", text)
    if strip_pua:
        for bad, good in PUA_REPLACEMENTS.items():
            cnt = text.count(bad)
            if cnt:
                stats["pua_replaced"] += cnt
                text = text.replace(bad, good)

    lines = text.splitlines()

    # Pass 1: 剥离孤立物理页码（跳过代码块内部）
    pass1: list[str] = []
    in_fence = False
    fence_char = ""
    for ln in lines:
        s = ln.strip()
        mf = re.match(r"^(`{3,}|~{3,})", s)
        if mf:
            if not in_fence:
                in_fence = True
                fence_char = mf.group(1)[0]
            elif s.startswith(fence_char * 3):
                in_fence = False
            pass1.append(ln)
            continue

        if not in_fence and strip_orphan_pages and re.match(r"^[-－—–\s]*(\d{1,4})[-－—–\s]*$", s):
            num_m = re.search(r"\d+", s)
            if num_m and int(num_m.group()) >= 2:
                stats["orphan_pages_removed"] += 1
                continue
        pass1.append(ln)

    if not fix_tables:
        cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(pass1)).strip() + "\n"
        return cleaned, stats

    # Pass 2: 修复 Markdown 表格列数错位（严格跳过代码块内部）
    pass2: list[str] = []
    in_fence = False
    fence_char = ""
    i = 0
    n = len(pass1)
    while i < n:
        ln = pass1[i]
        s = ln.strip()
        mf = re.match(r"^(`{3,}|~{3,})", s)
        if mf:
            if not in_fence:
                in_fence = True
                fence_char = mf.group(1)[0]
            elif s.startswith(fence_char * 3):
                in_fence = False
            pass2.append(ln)
            i += 1
            continue

        if not in_fence and s.startswith("|") and s.endswith("|") and len(s) > 2:
            block: list[str] = []
            while i < n and pass1[i].strip().startswith("|") and pass1[i].strip().endswith("|") and len(pass1[i].strip()) > 2:
                block.append(pass1[i].strip())
                i += 1

            target_cols = None
            for r in block[:3]:
                if re.match(r"^\|[\s:\-\|]+\|$", r):
                    target_cols = count_md_table_cols(r)
                    break
            if target_cols is None:
                target_cols = count_md_table_cols(block[0])

            for r in block:
                cells = split_md_table_row(r)
                if len(cells) != target_cols:
                    stats["table_rows_fixed"] += 1
                    is_sep = bool(re.match(r"^\|[\s:\-\|]+\|$", r))
                    if is_sep:
                        cells = ["---"] * target_cols
                    elif len(cells) < target_cols:
                        cells.extend([""] * (target_cols - len(cells)))
                    else:
                        cells = cells[: target_cols - 1] + ["；".join(c for c in cells[target_cols - 1 :] if c)]
                    r = "| " + " | ".join(cells) + " |"
                pass2.append(r)
        else:
            pass2.append(ln)
            i += 1

    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(pass2)).strip() + "\n"
    return cleaned, stats


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 确定性后处理清洗工具")
    ap.add_argument("file", help="待清洗 Markdown 文件路径")
    ap.add_argument("--in-place", action="store_true", help="原地写回")
    ap.add_argument("--out", default=None, help="输出到新文件路径")
    ap.add_argument("--no-pua", action="store_true", help="不替换 PUA 字符")
    ap.add_argument("--no-orphan-pages", action="store_true", help="不剥离孤立页码")
    ap.add_argument("--no-fix-tables", action="store_true", help="不修复表格列错位")
    args = ap.parse_args()

    src = Path(args.file).expanduser().resolve()
    if not src.exists():
        print(f"[ERR] 找不到文件: {src}")
        return 1

    raw = src.read_text(encoding="utf-8", errors="replace")
    cleaned, stats = clean_markdown_text(
        raw,
        strip_pua=not args.no_pua,
        strip_orphan_pages=not args.no_orphan_pages,
        fix_tables=not args.no_fix_tables,
    )

    if args.in_place:
        src.write_text(cleaned, encoding="utf-8")
        dest = src
    elif args.out:
        dest = Path(args.out).expanduser().resolve()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(cleaned, encoding="utf-8")
    else:
        dest = src.with_name(src.stem + "_cleaned" + src.suffix)
        dest.write_text(cleaned, encoding="utf-8")

    print(json.dumps({"file": str(dest), **stats}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
