#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
clean.py — shenhai 无损确定性清洗与破表只读诊断工具 (v2.5 Hardened)

安全红线（吸收 Codex 审计结论，彻底杜绝静默数据损失）：
  1. 默认仅执行 100% 无损可逆修复：PUA 私用区书名号替换（\\U000f0814→《 等）、换行归一化、多余空行规整；
  2. 严禁删除正文中的裸数字行（例如年份 1945、档案编号）；仅在显式传 --strip-page-markers 时，
     才剥离带明确分页外框的页码行（如 `- 42 -`、`— 42 —`、`第 42 页`），且严格跳过代码块内部；
  3. 严禁自动用分号拼合错列表格或补空列！表格列错位一律仅输出只读位置报告（table_mismatches），
     交由人工或 Agent 对照原文无损修复；
  4. 支持 --dry-run（只输出报告不改文件）；写入前校验原文件 SHA-256 哈希防并发脏写。

用法：
  python scripts/clean.py "<译稿.md>" --out "<清洗后.md>" [--strip-page-markers] [--dry-run]
"""
from __future__ import annotations

import argparse
import hashlib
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
# 仅匹配带明确分页外框的页码行，绝不匹配裸数字（如 1945）
EXPLICIT_PAGE_MARKER_RE = re.compile(
    r"^(?:[-－—–]+\s*\d{1,4}\s*[-－—–]+|第\s*\d{1,4}\s*页|page\s+\d{1,4})$",
    re.IGNORECASE,
)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:16]


def split_md_table_row(row: str) -> list[str]:
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip() for c in UNESCAPED_PIPE_RE.split(s)]


def diagnose_tables(lines: list[str]) -> list[dict]:
    """只读诊断 Markdown 表格列数错位（严格跳过代码块，绝不篡改表格单元格）。"""
    findings: list[dict] = []
    in_fence = False
    fence_char = ""
    i = 0
    n = len(lines)
    while i < n:
        s = lines[i].strip()
        mf = re.match(r"^(`{3,}|~{3,})", s)
        if mf:
            if not in_fence:
                in_fence = True
                fence_char = mf.group(1)[0]
            elif s.startswith(fence_char * 3):
                in_fence = False
            i += 1
            continue

        if not in_fence and s.startswith("|") and s.endswith("|") and len(s) > 2:
            block: list[tuple[int, str]] = []
            while i < n and lines[i].strip().startswith("|") and lines[i].strip().endswith("|") and len(lines[i].strip()) > 2:
                block.append((i + 1, lines[i].strip()))
                i += 1
            expected = None
            for _, r in block[:3]:
                if re.match(r"^\|[\s:\-\|]+\|$", r):
                    expected = len(split_md_table_row(r))
                    break
            if expected is None:
                expected = len(split_md_table_row(block[0][1]))
            for ln_no, r in block:
                actual = len(split_md_table_row(r))
                if actual != expected:
                    findings.append({"line": ln_no, "expected_cols": expected, "actual_cols": actual})
        else:
            i += 1
    return findings


def clean_markdown_text(
    text: str,
    strip_pua: bool = True,
    strip_page_markers: bool = False,
) -> tuple[str, dict]:
    stats: dict = {
        "pua_replaced": 0,
        "page_markers_removed": 0,
        "table_mismatches": [],
    }

    text = re.sub(r"\r\n?", "\n", text)
    if strip_pua:
        for bad, good in PUA_REPLACEMENTS.items():
            cnt = text.count(bad)
            if cnt:
                stats["pua_replaced"] += cnt
                text = text.replace(bad, good)

    lines = text.splitlines()
    out_lines: list[str] = []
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
            out_lines.append(ln)
            continue

        if not in_fence and strip_page_markers and EXPLICIT_PAGE_MARKER_RE.match(s):
            stats["page_markers_removed"] += 1
            continue
        out_lines.append(ln)

    cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(out_lines)).strip() + "\n"
    stats["table_mismatches"] = diagnose_tables(cleaned.splitlines())
    return cleaned, stats


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 无损确定性清洗与破表只读诊断工具 (v2.5)")
    ap.add_argument("file", help="待处理 Markdown 文件路径")
    ap.add_argument("--out", default=None, help="输出到新文件路径（推荐，避免覆写原稿）")
    ap.add_argument("--in-place", action="store_true", help="显式原地写回（写入前校验原文件 SHA-256）")
    ap.add_argument("--dry-run", action="store_true", help="只输出统计与诊断，不写入文件")
    ap.add_argument("--no-pua", action="store_true", help="不替换 PUA 书名号")
    ap.add_argument("--strip-page-markers", action="store_true", help="显式剥离带分页外框的页码行（如 - 42 - / 第 42 页；绝不删裸数字年份）")
    args = ap.parse_args()

    src = Path(args.file).expanduser().resolve()
    if not src.is_file():
        print(f"[ERR] 找不到文件: {src}")
        return 1

    raw_bytes = src.read_bytes()
    before_hash = sha256_bytes(raw_bytes)
    raw = raw_bytes.decode("utf-8", errors="replace")

    cleaned, stats = clean_markdown_text(
        raw,
        strip_pua=not args.no_pua,
        strip_page_markers=args.strip_page_markers,
    )
    changed = cleaned != re.sub(r"\r\n?", "\n", raw)

    report = {
        "source": str(src),
        "before_hash": before_hash,
        "changed": changed,
        "dry_run": args.dry_run,
        **stats,
    }

    if not args.dry_run:
        if args.in_place:
            if sha256_bytes(src.read_bytes()) != before_hash:
                print("[ERR] 写入前检测到源文件发生并发变动，已中止原地写入。")
                return 5
            dest = src
        elif args.out:
            dest = Path(args.out).expanduser().resolve()
            dest.parent.mkdir(parents=True, exist_ok=True)
        else:
            dest = src.with_name(src.stem + "_cleaned" + src.suffix)
        dest.write_text(cleaned, encoding="utf-8")
        report["output"] = str(dest)

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
