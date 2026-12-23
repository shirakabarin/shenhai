#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
env_check.py — shenhai 跨平台开源依赖与环境体检脚本 (v2.4)

零本机私人路径硬编码、零商业字体/商业工具依赖；所有自定义目录均支持通过环境变量注入：
  - SHENHAI_FONT_DIR : 自定义字体目录（可选）
  - TESSDATA_PREFIX  : Tesseract tessdata_best 模型目录（可选）
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent


def check_python() -> bool:
    v = sys.version_info
    ok = v >= (3, 10)
    print(f"Python: {'OK' if ok else 'WARN'}  {v.major}.{v.minor}.{v.micro} (要求 >= 3.10)")
    return ok


def check_pkg(mod: str, label: str | None = None) -> bool:
    name = label or mod
    try:
        __import__(mod)
        print(f"  {name}: OK")
        return True
    except ImportError:
        print(f"  {name}: MISSING")
        return False


def check_bin(cmd: str) -> bool:
    p = shutil.which(cmd)
    if p:
        print(f"  {cmd}: OK  ({p})")
        return True
    print(f"  {cmd}: MISSING")
    return False


def check_skill_integrity() -> bool:
    ok = True
    skill_md = SKILL_ROOT / "SKILL.md"
    refs = SKILL_ROOT / "references"
    if not skill_md.is_file() or not refs.is_dir():
        print(f"shenhai 规程: MISSING ({SKILL_ROOT})")
        return False

    ver = "unknown"
    for ln in skill_md.read_text(encoding="utf-8", errors="replace").splitlines()[:15]:
        if "version:" in ln:
            ver = ln.split("version:", 1)[1].strip().strip('"\'')
            break
    print(f"shenhai 规程: OK  {SKILL_ROOT} (v{ver})")

    lang_files = sorted(refs.glob("语种分册-*.md"))
    print(f"语种分册: OK  共 {len(lang_files)} 册")

    required_refs = [
        "规程细则-专名引文出处与成书体例.md",
        "出版级Typst中译本排版与图表铁律.md",
    ]
    missing = [r for r in required_refs if not (refs / r).is_file()]
    if missing:
        print(f"  [WARN] 缺少核心手册: {missing}")
        ok = False
    else:
        print("  核心手册: OK")
    return ok


def check_optional_env_assets() -> None:
    font_env = os.environ.get("SHENHAI_FONT_DIR", "").strip()
    if font_env and Path(font_env).is_dir():
        cnt = len(list(Path(font_env).glob("*.ttf"))) + len(list(Path(font_env).glob("*.otf")))
        print(f"自定义字体目录 (SHENHAI_FONT_DIR): OK  {font_env} ({cnt} 个字库文件)")
    else:
        print("字体配置: INFO  未设置 SHENHAI_FONT_DIR，将使用开源字体默认回退链（其他字体请自行选择并挂载）")

    tess_candidates = []
    if os.environ.get("TESSDATA_PREFIX"):
        tess_candidates.append(Path(os.environ["TESSDATA_PREFIX"]))
    for std in (Path("/usr/share/tesseract-ocr/5/tessdata"), Path("/usr/share/tessdata")):
        if std.is_dir():
            tess_candidates.append(std)
    for tc in tess_candidates:
        models = list(tc.glob("*.traineddata"))
        if models:
            print(f"Tesseract OCR 模型库: OK  {tc} ({len(models)} 个语言包)")
            return
    print("Tesseract OCR 模型库: INFO  未检测到 tessdata 模型目录（扫描件 OCR 为可选功能）")


def main() -> int:
    print("=" * 62)
    print(f" shenhai 环境体检 ({platform.system()} {platform.release()})")
    print("=" * 62)

    py_ok = check_python()
    sk_ok = check_skill_integrity()

    print("\nPython 开源依赖:")
    pypdf_ok = check_pkg("pypdf")
    pymupdf_ok = check_pkg("pymupdf")

    print("\n外部开源命令依赖:")
    typst_ok = check_bin("typst")
    pandoc_ok = check_bin("pandoc")
    pdftotext_ok = check_bin("pdftotext")
    check_bin("tesseract")

    print()
    check_optional_env_assets()

    print("\n" + "=" * 62)
    hard_missing = [n for n, ok in (("pypdf", pypdf_ok), ("pymupdf", pymupdf_ok), ("typst", typst_ok), ("pandoc", pandoc_ok)) if not ok]
    if py_ok and sk_ok and not hard_missing:
        msg = "环境就绪（核心预处理 / 增量状态机 / 门禁核查 / Typst 成书全链可用）"
        if not pdftotext_ok:
            msg += "；可选 pdftotext 未装，PDF 默认走 PyMuPDF (prep.py)"
        print(f"[OK] {msg}")
        return 0

    print(f"[WARN] 缺少核心开源依赖: {', '.join(hard_missing)}")
    if any(x in hard_missing for x in ("pypdf", "pymupdf")):
        print("  安装 Python 依赖: pip install pypdf pymupdf")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
