#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_pipeline.py — shenhai 严肃社科翻译流水线主控器 (v2.4)

子命令：
  init    初始化项目骨架
  prep    语义底本预处理与切块 (支持 PDF / EPUB / FB2 / MD 与 --request JSON)
  extract 传统逐页提取与分章（兼容旧项目）
  names   全书专名与同姓/字形近似碰撞扫描（支持 --lang auto）
  state   增量重译与术语变更脏检测状态机 (plan / record)
  batch   可选四道硬锁并发双阶段 API 批译引擎（不锁模型与厂商）
  clean   确定性清洗（PUA 替换、孤立页码剥离、错列表格自动修复）
  check   统一硬门禁核查（双语数字/术语 + 中文序数归一化 + 九项交付硬门禁）
  build   开源 Typst 成书排版（book / paper 双版式，支持 --request JSON）
  status  查看项目推进状态
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent


def run_cmd(cmd: list[str], desc: str) -> int:
    print(f"\n>>> [{desc}] 运行: {' '.join(cmd)}")
    res = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(f"[FAIL] [{desc}] 退出码: {res.returncode}")
    else:
        print(f"[OK] [{desc}] 完成")
    return res.returncode


def resolve_source(root: Path, explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser().resolve()
    state_file = root / "work" / "pipeline_state.json"
    if state_file.is_file():
        try:
            st = json.loads(state_file.read_text(encoding="utf-8"))
            if st.get("source_file"):
                return Path(st["source_file"]).expanduser().resolve()
        except Exception:
            pass
    return None


def cmd_init(args) -> int:
    root = Path(args.root).expanduser().resolve()
    for sub in ("work", "work/chunks", "正文", "校核记录", "成书"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    source_path = Path(args.source).expanduser().resolve() if args.source else None
    book_title = args.book_title or (source_path.stem if source_path else root.name)
    state = {
        "book_title": book_title,
        "source_file": str(source_path) if source_path else None,
        "status": "initialized",
    }
    (root / "work" / "pipeline_state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[OK] 项目骨架初始化完成: {root} (书名={book_title})")
    return 0


def cmd_prep(args) -> int:
    if args.request:
        cmd = [sys.executable, str(SCRIPT_DIR / "prep.py"), "--request", str(Path(args.request).expanduser().resolve())]
        return run_cmd(cmd, "语义底本预处理与切块")
    root = Path(args.root).expanduser().resolve()
    src = resolve_source(root, args.source)
    if not src or not src.is_file():
        print(f"[ERR] 未找到有效底本文件: {src}")
        return 1
    out_md = Path(args.out_md).expanduser().resolve() if args.out_md else (root / "work" / "_底本_semantic.md")
    chunks_dir = Path(args.chunks_dir).expanduser().resolve() if args.chunks_dir else (root / "work" / "chunks")
    cmd = [
        sys.executable, str(SCRIPT_DIR / "prep.py"),
        "--source", str(src),
        "--out-md", str(out_md),
        "--chunks-dir", str(chunks_dir),
        "--max-chars", str(args.max_chars),
    ]
    if args.assets_dir:
        cmd.extend(["--assets-dir", str(Path(args.assets_dir).expanduser().resolve())])
    return run_cmd(cmd, "语义底本预处理与切块")


def cmd_extract(args) -> int:
    root = Path(args.root).expanduser().resolve()
    src = resolve_source(root, args.source)
    if not src or not src.is_file():
        print(f"[ERR] 未找到有效底本文件: {src}")
        return 1
    cmd = [
        sys.executable, str(SCRIPT_DIR / "extract.py"),
        "--source", str(src),
        "--root", str(root),
        "--lang", args.lang or "auto",
    ]
    if args.book_title:
        cmd.extend(["--book-title", args.book_title])
    return run_cmd(cmd, "S1 逐页提取与分章")


def cmd_names(args) -> int:
    root = Path(args.root).expanduser().resolve()
    cmd = [
        sys.executable, str(SCRIPT_DIR / "names.py"),
        "--root", str(root),
        "--lang", args.lang or "auto",
        "--top", str(args.top),
    ]
    return run_cmd(cmd, "S3 全书专名与易混项扫描")


def cmd_state(args) -> int:
    cmd = [sys.executable, str(SCRIPT_DIR / "state.py"), args.state_action, "--root", str(Path(args.root).expanduser().resolve())]
    if args.chunks_dir:
        cmd.extend(["--chunks-dir", str(Path(args.chunks_dir).expanduser().resolve())])
    if args.out_dir and args.state_action != "context":
        cmd.extend(["--out-dir", str(Path(args.out_dir).expanduser().resolve())])
    if args.glossary:
        cmd.extend(["--glossary", str(Path(args.glossary).expanduser().resolve())])
    if args.state_action == "plan" and args.json:
        cmd.append("--json")
    if args.state_action == "record":
        if args.all:
            cmd.append("--all")
        if args.chunks:
            cmd.extend(["--chunks", args.chunks])
    if args.state_action == "context":
        cmd.extend(["--chunk", str(args.chunk)])
    return run_cmd(cmd, f"增量状态机 ({args.state_action})")


def cmd_batch(args) -> int:
    root = Path(args.root).expanduser().resolve()
    chunks_dir = Path(args.chunks_dir).expanduser().resolve() if args.chunks_dir else (root / "work" / "chunks")
    out_final = Path(args.out_final).expanduser().resolve() if args.out_final else (root / f"{root.name}_终稿.md")
    cmd = [
        sys.executable, str(SCRIPT_DIR / "batch_translate.py"),
        "--chunks-dir", str(chunks_dir),
        "--out-final", str(out_final),
        "--lang", args.lang,
        "--workers", str(args.workers),
    ]
    if args.glossary:
        cmd.extend(["--glossary", str(Path(args.glossary).expanduser().resolve())])
    if args.url:
        cmd.extend(["--url", args.url])
    if args.key:
        cmd.extend(["--key", args.key])
    if args.model:
        cmd.extend(["--model", args.model])
    if args.probe_only:
        cmd.append("--probe-only")
    return run_cmd(cmd, "双阶段并发批译流水线")


def cmd_clean(args) -> int:
    cmd = [sys.executable, str(SCRIPT_DIR / "clean.py"), str(Path(args.file).expanduser().resolve())]
    if args.in_place:
        cmd.append("--in-place")
    elif args.out:
        cmd.extend(["--out", str(Path(args.out).expanduser().resolve())])
    return run_cmd(cmd, "确定性后处理清洗")


def cmd_check(args) -> int:
    cmd = [sys.executable, str(SCRIPT_DIR / "check.py"), "--decimal", args.decimal, "--lang", args.lang]
    if args.file:
        cmd.extend(["--file", str(Path(args.file).expanduser().resolve())])
        if args.source:
            cmd.extend(["--source", str(Path(args.source).expanduser().resolve())])
        if args.glossary:
            cmd.extend(["--glossary", str(Path(args.glossary).expanduser().resolve())])
    else:
        cmd.extend(["--root", str(Path(args.root).expanduser().resolve()), "--json"])
        if args.chapter is not None:
            cmd.extend(["--chapter", str(args.chapter)])
    return run_cmd(cmd, "统一硬门禁核查")


def cmd_build(args) -> int:
    if args.request:
        cmd = [sys.executable, str(SCRIPT_DIR / "build_typst.py"), "--request", str(Path(args.request).expanduser().resolve())]
        return run_cmd(cmd, "S7 开源 Typst 成书排版")
    root = Path(args.root).expanduser().resolve()
    out_dir = root / "成书"
    out_dir.mkdir(parents=True, exist_ok=True)
    md_file: Path | None = None
    if args.md:
        md_file = Path(args.md).expanduser().resolve()
    else:
        full_mds = list(root.glob("*终稿*.md")) or list(root.glob("*完整*版*.md")) or list(root.glob("*中译*.md"))
        if full_mds:
            md_file = full_mds[0]
        else:
            body_files = sorted((root / "正文").glob("*.md"))
            if body_files:
                combined_md = root / f"{root.name}_合并译稿.md"
                lines = [f"# {root.name}\n"] + [bf.read_text(encoding="utf-8", errors="replace") + "\n\n" for bf in body_files]
                combined_md.write_text("\n".join(lines), encoding="utf-8")
                md_file = combined_md
    if not md_file or not md_file.is_file():
        print(f"[ERR] 未找到可供排版的 Markdown 译稿: {root}")
        return 1

    cmd = [
        sys.executable, str(SCRIPT_DIR / "build_typst.py"),
        "--md", str(md_file),
        "--out-dir", str(out_dir),
        "--style", args.style,
        "--trim", args.trim,
    ]
    if args.font_dir:
        cmd.extend(["--font-dir", str(Path(args.font_dir).expanduser().resolve())])
    if args.book_title:
        cmd.extend(["--book-title", args.book_title])
    if args.book_author:
        cmd.extend(["--book-author", args.book_author])
    if args.translator:
        cmd.extend(["--translator", args.translator])
    if args.keep_bold:
        cmd.append("--keep-bold")
    if args.keep_work:
        cmd.append("--keep-work")
    return run_cmd(cmd, f"S7 开源 Typst 成书排版 ({args.style})")


def cmd_status(args) -> int:
    root = Path(args.root).expanduser().resolve()
    print("=" * 60)
    print(f"shenhai 流水线状态: {root.name}")
    print("=" * 60)
    sem = root / "work" / "_底本_semantic.md"
    chunks = list((root / "work" / "chunks").glob("chunk_*.json")) if (root / "work" / "chunks").is_dir() else []
    st_f = root / "work" / "translation_state.json"
    rec_n = len(json.loads(st_f.read_text(encoding="utf-8")).get("chunks", {})) if st_f.is_file() else 0
    print(f"· 语义底本: {'已就绪' if sem.is_file() else '未生成'} | 切块: {len(chunks)} | 已登记快照: {rec_n}")
    body = list((root / "正文").glob("*.md")) if (root / "正文").is_dir() else []
    print(f"· 正文章节: {len(body)} 个")
    chk = root / "校核记录" / "_脚本核查结果.json"
    print(f"· 核查报告: {'已生成' if chk.is_file() else '未运行'}")
    pdfs = list((root / "成书").glob("*.pdf")) if (root / "成书").is_dir() else []
    print(f"· 成书 PDF: {len(pdfs)} 个" + (f" ({', '.join(p.name for p in pdfs[:3])})" if pdfs else ""))
    print("=" * 60)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 严肃社科翻译流水线主控器 (v2.4)")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init")
    p.add_argument("--root", required=True)
    p.add_argument("--source", default=None)
    p.add_argument("--book-title", default=None)

    p = sub.add_parser("prep")
    p.add_argument("--root", default=None)
    p.add_argument("--source", default=None)
    p.add_argument("--out-md", default=None)
    p.add_argument("--chunks-dir", default=None)
    p.add_argument("--assets-dir", default=None)
    p.add_argument("--max-chars", type=int, default=2400)
    p.add_argument("--request", default=None)

    p = sub.add_parser("extract")
    p.add_argument("--root", required=True)
    p.add_argument("--source", default=None)
    p.add_argument("--lang", default="auto")
    p.add_argument("--book-title", default=None)

    p = sub.add_parser("names")
    p.add_argument("--root", required=True)
    p.add_argument("--lang", default="auto")
    p.add_argument("--top", type=int, default=150)

    p = sub.add_parser("state")
    p.add_argument("state_action", choices=["plan", "record", "context"])
    p.add_argument("--root", required=True)
    p.add_argument("--chunks-dir", default=None)
    p.add_argument("--out-dir", default=None)
    p.add_argument("--glossary", default=None)
    p.add_argument("--json", action="store_true")
    p.add_argument("--all", action="store_true")
    p.add_argument("--chunks", default=None)
    p.add_argument("--chunk", type=int, default=0)

    p = sub.add_parser("batch")
    p.add_argument("--root", required=True)
    p.add_argument("--chunks-dir", default=None)
    p.add_argument("--out-final", default=None)
    p.add_argument("--glossary", default=None)
    p.add_argument("--lang", default="en")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--url", default=os.environ.get("OPENAI_BASE_URL", ""))
    p.add_argument("--key", default=os.environ.get("OPENAI_API_KEY", ""))
    p.add_argument("--model", default=os.environ.get("OPENAI_MODEL", ""))
    p.add_argument("--probe-only", action="store_true")

    p = sub.add_parser("clean")
    p.add_argument("--file", required=True)
    p.add_argument("--in-place", action="store_true")
    p.add_argument("--out", default=None)

    p = sub.add_parser("check")
    p.add_argument("--root", default=None)
    p.add_argument("--file", default=None)
    p.add_argument("--source", default=None)
    p.add_argument("--glossary", default=None)
    p.add_argument("--decimal", choices=("auto", "comma", "dot"), default="auto")
    p.add_argument("--lang", default="auto")
    p.add_argument("--chapter", type=int, default=None)

    p = sub.add_parser("build")
    p.add_argument("--root", default=None)
    p.add_argument("--md", default=None)
    p.add_argument("--style", default="book", choices=["book", "paper"])
    p.add_argument("--trim", default="a4", choices=["a4", "16k", "b5", "a5", "d32k", "32k"])
    p.add_argument("--font-dir", default=None)
    p.add_argument("--book-title", default=None)
    p.add_argument("--book-author", default=None)
    p.add_argument("--translator", default=None)
    p.add_argument("--keep-bold", action="store_true")
    p.add_argument("--keep-work", action="store_true")
    p.add_argument("--request", default=None)

    p = sub.add_parser("status")
    p.add_argument("--root", required=True)

    args = ap.parse_args()
    return {
        "init": cmd_init,
        "prep": cmd_prep,
        "extract": cmd_extract,
        "names": cmd_names,
        "state": cmd_state,
        "batch": cmd_batch,
        "clean": cmd_clean,
        "check": cmd_check,
        "build": cmd_build,
        "status": cmd_status,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
