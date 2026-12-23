#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
build_typst.py — shenhai 开源 Typst 出版级排版引擎 (v2.4)

特点：
  1. 默认全开源字体回退链（Source Serif 4 / STIX Two Text / Source Han Serif SC / Noto Serif CJK SC /
     Zhuque Fangsong / Source Han Sans / STIX Two Math / DejaVu Sans Mono / Libertinus Serif）；
     其他自定义字体请用户自行选择，通过 --font-dir 或环境变量 SHENHAI_FONT_DIR 挂载（支持可选 font_profile.json）。
  2. 双版式支持：--style book（专著成书）与 --style paper（紧凑学术论文）。
  3. 标准学术三线表（顶底 1.2pt、表头下 0.6pt、无竖线、表格内斜杠折行）与标题 sticky: true 防孤行。
  4. 防 Shell 注入：支持 --request <request.json> 传入书名/作者/译者/路径。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TRIM_PRESETS = {
    "a4":   {"w": 210, "h": 297, "top": 24, "bottom": 22, "inside": 24, "outside": 22, "fontsize": "10.5pt"},
    "16k":  {"w": 185, "h": 260, "top": 22, "bottom": 22, "inside": 24, "outside": 20, "fontsize": "10.5pt"},
    "b5":   {"w": 176, "h": 250, "top": 20, "bottom": 20, "inside": 22, "outside": 18, "fontsize": "10pt"},
    "a5":   {"w": 148, "h": 210, "top": 18, "bottom": 18, "inside": 20, "outside": 16, "fontsize": "9.5pt"},
    "d32k": {"w": 140, "h": 203, "top": 18, "bottom": 18, "inside": 20, "outside": 16, "fontsize": "9.5pt"},
    "32k":  {"w": 130, "h": 184, "top": 16, "bottom": 16, "inside": 18, "outside": 15, "fontsize": "9pt"},
}

INTERNAL_NOTE_PATTERNS = [
    re.compile(r"^>\s*(\*\*|__)?(源文件|提取方式|注意|已修正|说明|底本)", re.MULTILINE),
    re.compile(r"^\s*-\s*(\*\*|__)?(源文件|提取方式|已修正)", re.MULTILINE),
]

STRIP_NOISE_PATTERNS = [
    re.compile(r"^<!--\s*(?:PDF_)?P(?:age)?\s*:?\s*\d+\s*-->$", re.IGNORECASE),
    re.compile(r"^\[Provider:earticle\].*$", re.IGNORECASE),
]

BOLD_SPAN_RE = re.compile(r"\*\*([^*]+?)\*\*")


def resolve_font_dir(explicit_dir: str | None) -> Path | None:
    candidates: list[Path] = []
    if explicit_dir:
        candidates.append(Path(explicit_dir).expanduser().resolve())
    env_dir = os.environ.get("SHENHAI_FONT_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser().resolve())
    for c in candidates:
        if c.is_dir() and (any(c.glob("*.ttf")) or any(c.glob("*.otf"))):
            return c
    return None


def load_font_profile(font_dir: Path | None) -> dict[str, list[str]]:
    """若用户自定义字体目录内含可选 font_profile.json，则优先加载其字族配置。"""
    if not font_dir:
        return {}
    pf = font_dir / "font_profile.json"
    if pf.is_file():
        try:
            data = json.loads(pf.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def typst_escape_str(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def typst_escape_content(s: str) -> str:
    for ch in ("\\", "#", "$", "*", "_", "`", "<", ">", "@", "[", "]"):
        s = s.replace(ch, "\\" + ch)
    return s


def strip_internal_notes(text: str, strip_long_bold: bool = True) -> str:
    """仅在文档顶部元数据头区（正文首个 # 标题之前）剥离施工备忘，严禁误删正文中正常的 > 注意：引文或独立数字年份。"""
    text = (
        text.replace("\U000f0814", "《")
        .replace("\U000f0815", "》")
        .replace("\U000f0854", "《")
        .replace("\U000f0855", "》")
    )

    lines = text.splitlines(keepends=True)
    out: list[str] = []
    in_meta_block = False
    in_fence = False
    fence_char = ""
    seen_body_heading = False

    for idx, line in enumerate(lines):
        s = line.strip()
        mf = re.match(r"^(`{3,}|~{3,})", s)
        if mf:
            if not in_fence:
                in_fence = True
                fence_char = mf.group(1)[0]
            elif s.startswith(fence_char * 3):
                in_fence = False
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue

        if s.startswith("# "):
            seen_body_heading = True
            in_meta_block = False

        # 仅在首个 # 标题之前且前 20 行内剥离文件头施工元数据块，正文绝不误删
        if not seen_body_heading and idx < 20:
            if not in_meta_block and any(p.search(line) for p in INTERNAL_NOTE_PATTERNS):
                in_meta_block = True
                continue
            if in_meta_block:
                if s == "" or line.startswith(">") or line.startswith("  "):
                    continue
                in_meta_block = False

        if any(p.match(s) for p in STRIP_NOISE_PATTERNS):
            continue

        if strip_long_bold and len(s) > 45 and not s.startswith(("#", "|", ">", "!", "-", "* ")):
            line = BOLD_SPAN_RE.sub(r"\1", line)

        out.append(line)
    return "".join(out)


def convert_md_to_typst(md_path: Path, strip_long_bold: bool = True) -> str:
    pandoc_bin = shutil.which("pandoc")
    if not pandoc_bin:
        raise FileNotFoundError("未在系统 PATH 中找到 pandoc 可执行程序。")
    raw_md = md_path.read_text(encoding="utf-8", errors="replace")
    cleaned_md = strip_internal_notes(raw_md, strip_long_bold=strip_long_bold)

    cmd = [pandoc_bin, "-f", "markdown+tex_math_dollars+pipe_tables+footnotes", "-t", "typst"]
    res = subprocess.run(cmd, input=cleaned_md, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"Pandoc 转换 Typst 失败:\n{res.stderr}")
    return res.stdout


def _fmt_font_chain(items: list[str]) -> str:
    dedup = []
    for x in items:
        if x and x not in dedup:
            dedup.append(x)
    return ", ".join(f'"{typst_escape_str(x)}"' for x in dedup)


def generate_typst_document(
    body_typ: str,
    meta: dict,
    style: str = "book",
    trim: str = "a4",
    font_main: str | None = None,
    font_heading: str | None = None,
    font_kai: str | None = None,
    font_code: str | None = None,
    font_profile: dict[str, list[str]] | None = None,
    with_toc: bool = True,
    with_titlepage: bool = True,
) -> str:
    t = TRIM_PRESETS.get(trim, TRIM_PRESETS["a4"])
    fp = font_profile or {}

    title_raw = meta.get("title") or "未命名著作"
    author_raw = meta.get("author") or ""
    translator_raw = meta.get("translator") or ""
    orig_title_raw = meta.get("orig_title") or ""
    orig_pub_raw = meta.get("orig_pub") or ""
    source_note_raw = meta.get("source_note") or ""

    title_str = typst_escape_str(title_raw)
    author_str = typst_escape_str(author_raw)
    title_c = typst_escape_content(title_raw)
    author_c = typst_escape_content(author_raw)
    translator_c = typst_escape_content(translator_raw)

    # 纯开源默认字体链（支持通过 --font-main / font_profile.json 自定义覆盖）
    main_fonts = _fmt_font_chain(
        ([font_main] if font_main else [])
        + list(fp.get("main", []))
        + ["Source Serif 4", "STIX Two Text", "Source Han Serif SC", "Noto Serif CJK SC", "Libertinus Serif"]
    )
    heading_fonts = _fmt_font_chain(
        ([font_heading] if font_heading else [])
        + list(fp.get("heading", []))
        + ["Source Serif 4", "Source Han Sans", "Noto Sans CJK SC", "Source Han Serif SC", "Noto Serif CJK SC"]
    )
    kai_fonts = _fmt_font_chain(
        ([font_kai] if font_kai else [])
        + list(fp.get("quote", []))
        + ["Source Serif 4", "Zhuque Fangsong (technical preview)", "Source Han Serif SC", "Noto Serif CJK SC"]
    )
    code_fonts = _fmt_font_chain(
        ([font_code] if font_code else [])
        + list(fp.get("code", []))
        + ["JetBrains Mono", "DejaVu Sans Mono", "Fira Code"]
    )

    h1_break = "#pagebreak(weak: true)" if style == "book" else "#v(1.2em)"
    h1_size = "17pt" if style == "book" else "14pt"
    h1_align_open = "#align(center)[" if style == "book" else "#block(sticky: true)["
    h1_vtop = "#v(1.6cm)" if style == "book" else "#v(0.6em)"
    h1_vbot = "#v(1.0cm)" if style == "book" else "#v(0.5em)"

    header_typ = f"""// ============================================================
// shenhai Typst Publishing Engine (v2.5) — style={style}, trim={trim}
// ============================================================

#set document(title: "{title_str}", author: "{author_str}")
#let in_body = state("in_body", {"false" if style == "book" else "true"})

#set page(
  width: {t['w']}mm,
  height: {t['h']}mm,
  margin: (top: {t['top']}mm, bottom: {t['bottom']}mm, inside: {t['inside']}mm, outside: {t['outside']}mm),
  header: context {{
    if in_body.get() {{
      let p = counter(page).get().first()
      if p > 1 {{
        align(if calc.even(p) {{ left }} else {{ right }})[
          #text(font: ({kai_fonts}), size: 8.5pt, fill: rgb("#555555"))[{title_c}]
        ]
        v(-0.6em)
        line(length: 100%, stroke: 0.4pt + luma(200))
      }}
    }}
  }},
  footer: context {{
    if in_body.get() {{
      let p = counter(page).get().first()
      align(center)[#text(size: 9pt, fill: rgb("#333333"))[#p]]
    }}
  }},
)

#set text(
  font: ({main_fonts}),
  size: {t['fontsize']},
  fill: rgb("#111111"),
  lang: "zh",
  region: "cn",
)

#show math.equation: set text(font: ("STIX Two Math", "New Computer Modern Math"))

#set par(
  first-line-indent: (amount: 2em, all: true),
  leading: 0.85em,
  spacing: 0.7em,
  justify: true,
)

#show quote: it => [
  #v(0.5em)
  #pad(left: 2em, right: 1em)[
    #set par(first-line-indent: 0em)
    #text(font: ({kai_fonts}), size: 0.95em, fill: rgb("#222222"))[#it.body]
  ]
  #v(0.5em)
]

#show raw.where(block: true): it => [
  #v(0.5em)
  #block(
    fill: rgb("#F6F8FA"),
    stroke: 0.4pt + luma(220),
    inset: (x: 9pt, y: 7pt),
    radius: 2pt,
    width: 100%,
    breakable: true,
    text(font: ({code_fonts}), size: 8.5pt, fill: rgb("#111111"))[#it],
  )
  #v(0.5em)
]

#show raw.where(block: false): it => box(
  fill: rgb("#F2F4F7"),
  inset: (x: 2.5pt, y: 0pt),
  outset: (y: 2pt),
  radius: 1.5pt,
  text(font: ({code_fonts}), size: 0.88em, fill: rgb("#111111"))[#it],
)

// 标准学术三线表
#set table(
  stroke: (x, y) => (
    top: if y == 0 {{ 1.2pt + rgb("#111111") }} else if y == 1 {{ 0.6pt + rgb("#111111") }} else {{ none }},
    bottom: 1.2pt + rgb("#111111"),
    left: none,
    right: none,
  ),
  inset: (x: 5pt, y: 4pt),
  align: left + horizon,
)
#show table: it => {{
  set text(size: 9pt)
  set par(first-line-indent: 0em, justify: false)
  show "/": s => {{ s; sym.zws }}
  it
}}

#show heading.where(level: 1): it => [
  {h1_break}
  {h1_vtop}
  {h1_align_open}
    #set par(first-line-indent: 0em)
    #text(font: ({heading_fonts}), size: {h1_size}, weight: "bold")[#it.body]
  ]
  {h1_vbot}
]

#show heading.where(level: 2): it => block(sticky: true)[
  #v(1.1em)
  #set par(first-line-indent: 0em)
  #text(font: ({heading_fonts}), size: 13pt, weight: "bold")[#it.body]
  #v(0.45em)
]

#show heading.where(level: 3): it => block(sticky: true)[
  #v(0.9em)
  #set par(first-line-indent: 0em)
  #text(font: ({heading_fonts}), size: 11.2pt, weight: "bold")[#it.body]
  #v(0.35em)
]

#set footnote(numbering: "1")
#show footnote.entry: set text(size: 8.8pt)
"""

    pages = [header_typ]
    orig_title_c = typst_escape_content(orig_title_raw) if orig_title_raw else ""

    if style == "paper":
        meta_lines = []
        if author_c:
            meta_lines.append("作者：" + author_c)
        if translator_c:
            meta_lines.append("译者：" + translator_c)
        meta_joined = "　｜　".join(meta_lines)
        orig_block = (
            '#v(0.35em)\n  #text(font: (' + kai_fonts + '), size: 10pt, fill: rgb("#444444"))[' + orig_title_c + ']'
            if orig_title_c else ""
        )
        meta_block = (
            '#v(0.45em)\n  #text(font: (' + kai_fonts + '), size: 10pt)[' + meta_joined + ']'
            if meta_joined else ""
        )
        pages.append(
            "\n#block(width: 100%, below: 1.2em)[\n"
            '  #set par(first-line-indent: 0em)\n'
            '  #line(length: 100%, stroke: 1pt + rgb("#111111"))\n'
            "  #v(0.6em)\n"
            f'  #text(font: ({heading_fonts}), size: 18pt, weight: "bold")[{title_c}]\n'
            f"  {orig_block}\n"
            f"  {meta_block}\n"
            "  #v(0.5em)\n"
            "  #line(length: 100%, stroke: 0.5pt + luma(160))\n"
            "]\n"
        )
    else:
        if with_titlepage:
            orig_tp = (
                '#v(0.6cm)\n  #text(font: (' + kai_fonts + '), size: 11pt, fill: rgb("#444444"))[' + orig_title_c + ']'
                if orig_title_c else ""
            )
            author_tp = (
                '#text(font: (' + kai_fonts + '), size: 12.5pt)[作者：' + author_c + ']'
                if author_c else ""
            )
            trans_tp = (
                '#v(0.5cm)\n  #text(font: (' + kai_fonts + '), size: 11.5pt)[译者：' + translator_c + ']'
                if translator_c else ""
            )
            pages.append(
                "\n#align(center + horizon)[\n"
                "  #set par(first-line-indent: 0em)\n"
                f'  #text(font: ({heading_fonts}), size: 22pt, weight: "bold")[{title_c}]\n'
                f"  {orig_tp}\n"
                "  #v(1.4cm)\n"
                f"  {author_tp}\n"
                f"  {trans_tp}\n"
                "]\n#pagebreak()\n"
            )
            if orig_title_raw or orig_pub_raw or source_note_raw:
                info_rows = []
                if orig_title_raw:
                    info_rows.append("原书名：" + orig_title_c)
                if orig_pub_raw:
                    info_rows.append("原版出版信息：" + typst_escape_content(orig_pub_raw))
                if source_note_raw:
                    info_rows.append("底本说明：" + typst_escape_content(source_note_raw))
                info_body = " \\\n      ".join(info_rows)
                pages.append(
                    "\n#align(bottom)[\n"
                    "  #block(\n"
                    "    stroke: (top: 0.5pt + luma(180)),\n"
                    "    inset: (top: 10pt),\n"
                    "    width: 100%,\n"
                    "    {\n"
                    "      set par(first-line-indent: 0em)\n"
                    '      text(size: 9pt, fill: rgb("#444444"))[\n'
                    f"        {info_body}\n"
                    "      ]\n"
                    "    }\n"
                    "  )\n"
                    "]\n#pagebreak()\n"
                )
        if with_toc:
            pages.append(
                "\n#outline(\n"
                "  title: [目　录],\n"
                "  indent: 1.5em,\n"
                "  depth: 2,\n"
                ")\n#pagebreak()\n"
            )
        # 进入正文：开启页眉页脚并重置页码从 1 起计
        pages.append("\n#in_body.update(true)\n#counter(page).update(1)\n")

    pages.append(body_typ)
    return "\n".join(pages)


def compile_typst(typ_file: Path, out_pdf: Path, font_dir: Path | None = None, ignore_system_fonts: bool = False) -> None:
    typst_bin = shutil.which("typst")
    if not typst_bin:
        raise FileNotFoundError("未在系统 PATH 中找到 typst 可执行程序。")
    cmd = [typst_bin, "compile"]
    if font_dir and font_dir.is_dir():
        cmd.extend(["--font-path", str(font_dir.resolve())])
        if ignore_system_fonts:
            cmd.append("--ignore-system-fonts")
    cmd.extend([str(typ_file), str(out_pdf)])

    res = subprocess.run(cmd, cwd=str(typ_file.parent), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        raise RuntimeError(f"Typst 编译失败:\n{res.stderr}")


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 开源 Typst 排版引擎 (v2.4)")
    ap.add_argument("--request", default=None, help="JSON 参数文件（防 Shell 注入）")
    ap.add_argument("--md", default=None, help="译稿 Markdown 文件路径")
    ap.add_argument("--out-dir", default=None, help="成书输出目录")
    ap.add_argument("--style", default="book", choices=["book", "paper"])
    ap.add_argument("--trim", default="a4", choices=sorted(TRIM_PRESETS.keys()))
    ap.add_argument("--book-title", default=None)
    ap.add_argument("--book-author", default=None)
    ap.add_argument("--translator", default=None)
    ap.add_argument("--orig-title", default=None)
    ap.add_argument("--orig-pub", default=None)
    ap.add_argument("--source-note", default=None)
    ap.add_argument("--font-main", default=None)
    ap.add_argument("--font-heading", default=None)
    ap.add_argument("--font-kai", default=None)
    ap.add_argument("--font-code", default=None)
    ap.add_argument("--font-dir", default=None, help="自定义字体目录（默认探测 SHENHAI_FONT_DIR）")
    ap.add_argument("--use-system-fonts", action="store_true")
    ap.add_argument("--no-toc", action="store_true")
    ap.add_argument("--no-titlepage", action="store_true")
    ap.add_argument("--keep-bold", action="store_true")
    ap.add_argument("--keep-work", action="store_true")
    args = ap.parse_args()

    cfg = {}
    if args.request:
        req_p = Path(args.request).expanduser().resolve()
        if not req_p.is_file():
            print(f"[ERR] 找不到参数文件: {req_p}")
            return 1
        cfg = json.loads(req_p.read_text(encoding="utf-8"))

    md_arg = args.md or cfg.get("md")
    out_arg = args.out_dir or cfg.get("out_dir")
    if not md_arg or not out_arg:
        print("[ERR] 必须提供 --md 与 --out-dir（或在 --request JSON 中指定）")
        return 1

    md_path = Path(md_arg).expanduser().resolve()
    out_dir = Path(out_arg).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not md_path.is_file():
        print(f"[ERR] 找不到译稿文件: {md_path}")
        return 1

    title = args.book_title or cfg.get("book_title")
    raw_head = md_path.read_text(encoding="utf-8", errors="replace")[:1500]
    m = re.search(r"^#\s+(.+)$", raw_head, re.MULTILINE)
    if not title and m:
        title = m.group(1).strip()
    title = title or md_path.stem

    meta = {
        "title": title,
        "author": args.book_author or cfg.get("book_author") or "",
        "translator": args.translator or cfg.get("translator") or "",
        "orig_title": args.orig_title or cfg.get("orig_title") or "",
        "orig_pub": args.orig_pub or cfg.get("orig_pub") or "",
        "source_note": args.source_note or cfg.get("source_note") or "",
    }

    font_dir = resolve_font_dir(args.font_dir or cfg.get("font_dir"))
    font_profile = load_font_profile(font_dir)

    body_typ = convert_md_to_typst(md_path, strip_long_bold=not args.keep_bold)
    full_typst = generate_typst_document(
        body_typ=body_typ,
        meta=meta,
        style=cfg.get("style", args.style),
        trim=cfg.get("trim", args.trim),
        font_main=args.font_main or cfg.get("font_main"),
        font_heading=args.font_heading or cfg.get("font_heading"),
        font_kai=args.font_kai or cfg.get("font_kai"),
        font_code=args.font_code or cfg.get("font_code"),
        font_profile=font_profile,
        with_toc=not args.no_toc,
        with_titlepage=not args.no_titlepage,
    )

    safe_title = re.sub(r'[\\/:*?"<>|]', "_", title)
    typ_file = out_dir / f"{safe_title}_typst.typ"
    out_pdf = out_dir / f"{safe_title}_中译版.pdf"
    typ_file.write_text(full_typst, encoding="utf-8")

    ignore_sys = bool(font_dir and not args.use_system_fonts)
    try:
        compile_typst(typ_file, out_pdf, font_dir=font_dir, ignore_system_fonts=ignore_sys)
    except Exception as e:
        print(f"[ERR] Typst 编译失败: {e}")
        return 4

    if not out_pdf.exists() or out_pdf.stat().st_size < 1000:
        print(f"[ERR] 生成的 PDF 异常或过小: {out_pdf}")
        return 4

    print(f"[OK] 成书 PDF 已生成: {out_pdf} ({out_pdf.stat().st_size / 1024:.1f} KB)")
    if not args.keep_work and typ_file.exists():
        typ_file.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
