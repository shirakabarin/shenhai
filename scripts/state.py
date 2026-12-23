#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
state.py — shenhai 基于 Hash 的增量翻译与术语变更脏检测状态机

借鉴增量构建与状态追踪思想，解决大部头社科著作“中途修订词汇表导致全书返工”痛点：
  1. 对每个 chunk 计算 source_hash，并记录落盘译稿时的 output_hash 与词汇表快照；
  2. 执行 `plan` 时逐块判定状态：
     - empty_output           : 尚无有效译稿
     - source_hash_changed    : 底本切片已变动
     - glossary_term_mismatch : 词汇表新增或修订了某词条译名，且该块原文命中该词条但译稿未含最新译名
     - up_to_date             : 与底本和词汇表一致，可直接跳过
  3. 执行 `record` 将已确认的译稿快照写入 `<root>/work/translation_state.json`。

用法：
  python scripts/state.py plan   --root "<项目目录>" [--chunks-dir ...] [--out-dir ...] [--glossary ...] [--json]
  python scripts/state.py record --root "<项目目录>" [--chunks 0,3,5 | --all] [--chunks-dir ...] [--out-dir ...] [--glossary ...]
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


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


def load_glossary_pairs(root: Path, explicit: str | None = None) -> dict[str, str]:
    files: list[Path] = []
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if p.is_file():
            files.append(p)
    else:
        files.extend(sorted(root.glob("*词汇表*.md")))
        files.extend(sorted(root.glob("*术语表*.md")))

    pairs: dict[str, str] = {}
    for fp in files:
        for line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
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


def resolve_dirs(root: Path, chunks_dir: str | None, out_dir: str | None) -> tuple[Path, Path, Path]:
    cdir = Path(chunks_dir).expanduser().resolve() if chunks_dir else (root / "work" / "chunks")
    if out_dir:
        odir = Path(out_dir).expanduser().resolve()
    else:
        # 优先使用 trans_p2，其次 trans_chunks
        p2 = root / "work" / "trans_p2"
        odir = p2 if p2.is_dir() else (root / "work" / "trans_chunks")
    state_file = root / "work" / "translation_state.json"
    return cdir, odir, state_file


def find_chunk_output(out_dir: Path, idx: int) -> Path | None:
    if not out_dir.is_dir():
        return None
    for name in (f"p2_{idx:04d}.md", f"output_chunk_{idx:04d}.md", f"chunk_{idx:04d}.md"):
        p = out_dir / name
        if p.is_file():
            return p
    return None


def matched_terms_in_source(src_text: str, glossary: dict[str, str]) -> dict[str, str]:
    """找出当前 chunk 原文中出现的词汇表词条（拉丁词忽略大小写，词边界防子串误伤）。"""
    matched: dict[str, str] = {}
    src_lower = src_text.lower()
    for term, target in glossary.items():
        if not term or not target:
            continue
        if re.fullmatch(r"[A-Za-z0-9\- ]+", term):
            pat = re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", re.IGNORECASE)
            if pat.search(src_text):
                matched[term] = target
        else:
            if term.lower() in src_lower:
                matched[term] = target
    return matched


def load_state(state_file: Path) -> dict:
    if state_file.is_file():
        try:
            return json.loads(state_file.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"version": 1, "chunks": {}}


def cmd_plan(args) -> int:
    root = Path(args.root).expanduser().resolve()
    cdir, odir, state_file = resolve_dirs(root, args.chunks_dir, args.out_dir)
    if not cdir.is_dir():
        print(f"[ERR] 找不到切片目录: {cdir}（请先运行 prep.py 生成语义切块）")
        return 1

    chunk_files = sorted(cdir.glob("chunk_*.json"))
    glossary = load_glossary_pairs(root, args.glossary)
    state = load_state(state_file)
    recorded = state.get("chunks", {})

    plan_items = []
    counts = {"translate": 0, "update": 0, "up_to_date": 0}

    for cf in chunk_files:
        ch = json.loads(cf.read_text(encoding="utf-8"))
        idx = int(ch["index"])
        cid = f"chunk_{idx:04d}"
        src_text = ch.get("text", "")
        src_hash = sha256_text(src_text)
        out_f = find_chunk_output(odir, idx)
        out_text = out_f.read_text(encoding="utf-8", errors="replace").strip() if out_f else ""

        rec = recorded.get(cid, {})
        reasons: list[str] = []
        mismatched_terms: list[dict] = []

        if len(out_text) < 5:
            reasons.append("empty_output")
        else:
            if rec.get("source_hash") and rec.get("source_hash") != src_hash:
                reasons.append("source_hash_changed")
            hits = matched_terms_in_source(src_text, glossary)
            rec_terms = rec.get("glossary_targets", {})
            for src_term, expected_tgt in hits.items():
                if expected_tgt not in out_text:
                    prev_tgt = rec_terms.get(src_term)
                    mismatched_terms.append({
                        "source": src_term,
                        "expected_target": expected_tgt,
                        "previous_target": prev_tgt,
                    })
            if mismatched_terms:
                reasons.append("glossary_term_mismatch")

        if not reasons:
            action = "up_to_date"
        elif "empty_output" in reasons or "source_hash_changed" in reasons:
            action = "translate"
        else:
            action = "update"
        counts[action] += 1

        plan_items.append({
            "id": cid,
            "index": idx,
            "chapter": ch.get("chapter", ""),
            "action": action,
            "reasons": reasons,
            "mismatched_terms": mismatched_terms,
            "output_file": str(out_f) if out_f else None,
        })

    report = {
        "root": str(root),
        "chunks_dir": str(cdir),
        "out_dir": str(odir),
        "glossary_entries": len(glossary),
        "summary": counts,
        "total_chunks": len(plan_items),
        "chunks": plan_items,
    }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 62)
        print(f" shenhai 增量翻译状态规划 ({root.name})")
        print("=" * 62)
        print(f" 总切片: {len(plan_items)} | 最新可跳过: {counts['up_to_date']} | 需初译/重译: {counts['translate']} | 仅术语更新: {counts['update']}")
        for it in plan_items:
            if it["action"] != "up_to_date":
                extra = ""
                if it["mismatched_terms"]:
                    extra = " -> " + ", ".join(f"{m['source']}⇒{m['expected_target']}" for m in it["mismatched_terms"][:4])
                print(f"   [{it['action']:9s}] {it['id']} ({','.join(it['reasons'])}){extra}")
        print("=" * 62)
    return 0


def cmd_record(args) -> int:
    root = Path(args.root).expanduser().resolve()
    cdir, odir, state_file = resolve_dirs(root, args.chunks_dir, args.out_dir)
    if not cdir.is_dir():
        print(f"[ERR] 找不到切片目录: {cdir}")
        return 1

    target_indices: set[int] | None = None
    if args.chunks:
        target_indices = {int(x.strip()) for x in args.chunks.split(",") if x.strip().isdigit()}
    elif not args.all:
        print("[ERR] 请指定 --all 或 --chunks 0,1,2")
        return 1

    glossary = load_glossary_pairs(root, args.glossary)
    state = load_state(state_file)
    rec_map = state.setdefault("chunks", {})
    recorded_cnt = 0

    for cf in sorted(cdir.glob("chunk_*.json")):
        ch = json.loads(cf.read_text(encoding="utf-8"))
        idx = int(ch["index"])
        if target_indices is not None and idx not in target_indices:
            continue
        out_f = find_chunk_output(odir, idx)
        if not out_f:
            continue
        out_text = out_f.read_text(encoding="utf-8", errors="replace").strip()
        if len(out_text) < 5:
            continue
        src_text = ch.get("text", "")
        cid = f"chunk_{idx:04d}"
        rec_map[cid] = {
            "source_hash": sha256_text(src_text),
            "output_hash": sha256_text(out_text),
            "glossary_targets": matched_terms_in_source(src_text, glossary),
        }
        recorded_cnt += 1

    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] 已记录 {recorded_cnt} 个切片状态快照 -> {state_file}")
    return 0


def cmd_context(args) -> int:
    """Multi-Knowledge Fusion：为指定 chunk 打包最小高信噪比上下文（章节面包屑 + 只读前文 + 仅本块命中的词汇表子集）。"""
    root = Path(args.root).expanduser().resolve()
    cdir, _, _ = resolve_dirs(root, args.chunks_dir, None)
    cf = cdir / f"chunk_{args.chunk:04d}.json"
    if not cf.is_file():
        print(f"[ERR] 找不到切片文件: {cf}")
        return 1
    ch = json.loads(cf.read_text(encoding="utf-8"))
    src_text = ch.get("text", "")
    glossary = load_glossary_pairs(root, args.glossary)
    hits = matched_terms_in_source(src_text, glossary)
    bundle = {
        "index": ch.get("index", args.chunk),
        "breadcrumb": f"{root.name} > {ch.get('chapter', '')}",
        "prev_context_readonly": ch.get("prev_context_readonly", ""),
        "chunk_glossary_subset": hits,
        "glossary_total": len(glossary),
        "glossary_matched": len(hits),
        "chars": len(src_text),
    }
    print(json.dumps(bundle, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 增量重译、术语脏检测与动态上下文打包状态机")
    sub = ap.add_subparsers(dest="action", required=True)

    for name in ("plan", "record", "context"):
        p = sub.add_parser(name)
        p.add_argument("--root", required=True, help="项目根目录")
        p.add_argument("--chunks-dir", default=None)
        p.add_argument("--glossary", default=None)
        if name in ("plan", "record"):
            p.add_argument("--out-dir", default=None)
        if name == "plan":
            p.add_argument("--json", action="store_true", help="以 JSON 输出规划结果")
        elif name == "record":
            p.add_argument("--all", action="store_true", help="记录所有已有译稿的切片")
            p.add_argument("--chunks", default=None, help="逗号分隔的切片编号，如 0,3,5")
        else:
            p.add_argument("--chunk", type=int, required=True, help="切片编号（整数）")

    args = ap.parse_args()
    if args.action == "plan":
        return cmd_plan(args)
    if args.action == "record":
        return cmd_record(args)
    return cmd_context(args)


if __name__ == "__main__":
    raise SystemExit(main())
