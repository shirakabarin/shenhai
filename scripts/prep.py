#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prep.py — shenhai §1.2 统一语义底本预处理器 & 语义切块引擎 (v2.4)

支持格式：.pdf (PyMuPDF)、.epub (纯标准库 spine 解析)、.fb2 (XML)、.md / .txt
核心特性：
  1. PDF：剥离页眉/孤立页码、合并行尾连字符与跨页未完句、图版采用浮动队列仅在完整句号后落位；
  2. EPUB / FB2：按原生目录脊（spine）与章节结构解析，零页码污染、零跨页断句；
  3. 语义切块：仅在完整自然段与章节边界切分，每块附带 prev_context_readonly（前 2 句只读上文）；
  4. 防 Shell 注入：支持 --request <request.json> 读取路径与参数，避免复杂书名拼入命令行。

用法：
  python scripts/prep.py --source "<底本.pdf|epub|fb2|md>" --out-md "<底本_semantic.md>" \
      [--chunks-dir "<work/chunks>"] [--max-chars 2400]
  python scripts/prep.py --request "<work/request.json>"
"""
from __future__ import annotations

import argparse
import html
import json
import os
import posixpath
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HEADING_L1_RE = re.compile(
    r"^(?:"
    r"(?:Глава|ГЛАВА|Часть|ЧАСТЬ|ВВЕДЕНИЕ|ЗАКЛЮЧЕНИЕ|ПРИЛОЖЕНИЕ)\b|"
    r"(?:Chapter|CHAPTER|Part|PART|Introduction|INTRODUCTION|Conclusion|CONCLUSION|Appendix|APPENDIX)\s+(?:[IVXLCDM]+|\d+)\b|"
    r"(?:Kapitel|KAPITEL|Teil|TEIL|Rozdział|ROZDZIAŁ|Chapitre|CHAPITRE|Capítulo|Capitolo|Luku)\s+(?:[IVXLCDM]+|\d+)\b|"
    r"第\s*[0-9０-９一二三四五六七八九十百]+\s*[章部篇卷]"
    r")"
)
HEADING_L2_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.?\s+[\u4e00-\u9fffA-Za-zА-ЯЁ]")
SENT_END_RE = re.compile(r"[.!?。！？…»\"”\)\]]+$")
LOWER_START_RE = re.compile(r"^[a-zа-яёà-öø-ÿ]")


class _XHTMLToMarkdown(HTMLParser):
    """轻量无依赖 EPUB XHTML -> Markdown 提取器（保留标题、段落、块引文与列表）。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._buf: list[str] = []
        self._tag_stack: list[str] = []
        self._skip_depth = 0

    def _flush(self, prefix: str = ""):
        text = " ".join("".join(self._buf).split()).strip()
        self._buf.clear()
        if text:
            self.blocks.append(f"{prefix}{text}" if prefix else text)

    def handle_starttag(self, tag: str, attrs):
        t = tag.lower()
        if t in ("script", "style", "head", "nav"):
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t in ("h1", "h2", "h3", "h4", "p", "div", "blockquote", "li"):
            if self._buf:
                self._flush()
            self._tag_stack.append(t)
        elif t == "br":
            self._buf.append("\n")

    def handle_endtag(self, tag: str):
        t = tag.lower()
        if t in ("script", "style", "head", "nav") and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if t in ("h1", "h2", "h3", "h4"):
            lvl = int(t[1])
            self._flush("#" * lvl + " ")
            if self._tag_stack and self._tag_stack[-1] == t:
                self._tag_stack.pop()
        elif t == "blockquote":
            self._flush("> ")
            if self._tag_stack and self._tag_stack[-1] == t:
                self._tag_stack.pop()
        elif t == "li":
            self._flush("- ")
            if self._tag_stack and self._tag_stack[-1] == t:
                self._tag_stack.pop()
        elif t in ("p", "div"):
            self._flush()
            if self._tag_stack and self._tag_stack[-1] == t:
                self._tag_stack.pop()

    def handle_data(self, data: str):
        if not self._skip_depth:
            self._buf.append(html.unescape(data))


def clean_epub_to_semantic_md(epub_path: Path, out_md: Path) -> tuple[str, int]:
    """按 EPUB OPF spine 顺序解析全部 XHTML 章节为干净语义 Markdown。"""
    blocks: list[str] = []
    with zipfile.ZipFile(str(epub_path), "r") as zf:
        names = set(zf.namelist())
        opf_path = None
        if "META-INF/container.xml" in names:
            c_root = ET.fromstring(zf.read("META-INF/container.xml"))
            for elem in c_root.iter():
                if elem.tag.endswith("rootfile") and elem.attrib.get("full-path"):
                    opf_path = elem.attrib["full-path"]
                    break

        spine_files: list[str] = []
        if opf_path and opf_path in names:
            opf_root = ET.fromstring(zf.read(opf_path))
            opf_dir = posixpath.dirname(opf_path)
            manifest: dict[str, str] = {}
            for elem in opf_root.iter():
                if elem.tag.endswith("item") and elem.attrib.get("id") and elem.attrib.get("href"):
                    href = elem.attrib["href"].split("#")[0]
                    full_href = posixpath.normpath(posixpath.join(opf_dir, href)) if opf_dir else href
                    manifest[elem.attrib["id"]] = full_href
            for elem in opf_root.iter():
                if elem.tag.endswith("itemref") and elem.attrib.get("idref"):
                    href = manifest.get(elem.attrib["idref"])
                    if href and href in names:
                        spine_files.append(href)

        if not spine_files:
            spine_files = sorted(n for n in names if n.lower().endswith((".xhtml", ".html", ".htm")))

        for sf in spine_files:
            raw_html = zf.read(sf).decode("utf-8", errors="replace")
            parser = _XHTMLToMarkdown()
            parser.feed(raw_html)
            parser._flush()
            blocks.extend(parser.blocks)

    full_md = re.sub(r"\n{3,}", "\n\n", "\n\n".join(blocks)).strip() + "\n"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(full_md, encoding="utf-8")
    return full_md, len(blocks)


def clean_pdf_to_semantic_md(
    pdf_path: Path,
    out_md: Path,
    assets_dir: Path | None = None,
    caption_map_path: Path | None = None,
    start_page: int = 1,
    end_page: int | None = None,
) -> tuple[str, int]:
    import pymupdf

    doc = pymupdf.open(str(pdf_path))
    total_pages = len(doc)
    end_page = min(end_page or total_pages, total_pages)

    cap_map: dict[str, str] = {}
    if caption_map_path and caption_map_path.exists():
        cap_map = json.loads(caption_map_path.read_text(encoding="utf-8"))

    page_assets: dict[int, list[str]] = {}
    if assets_dir and assets_dir.exists():
        rel_dir = assets_dir.name
        for fn in sorted(os.listdir(assets_dir)):
            m = re.match(r"(?:p|doc_p|page_?)(\d+)_", fn, re.IGNORECASE)
            if m:
                p = int(m.group(1))
                cap = cap_map.get(fn, f"图：原书第{p}页图版")
                page_assets.setdefault(p, []).append(f"![{cap}]({rel_dir}/{fn})")

    stream_blocks: list[dict] = []
    pending_figs: list[dict] = []

    for idx in range(start_page - 1, end_page):
        pno = idx + 1
        raw = doc[idx].get_text("text")
        lines = [ln.rstrip() for ln in raw.splitlines()]

        while lines and (not lines[0].strip() or re.match(r"^[\-\s—–]*\d{1,4}[\-\s—–]*$", lines[0].strip())):
            lines.pop(0)
        while lines and (not lines[-1].strip() or re.match(r"^[\-\s—–]*\d{1,4}[\-\s—–]*$", lines[-1].strip())):
            lines.pop()

        if pno in page_assets:
            for img_md in page_assets[pno]:
                pending_figs.append({"type": "figure", "text": img_md, "page": pno})

        if not lines:
            continue

        joined_page = "\n".join(lines).strip()
        is_fig_legend_page = bool(
            pno in page_assets
            and (len(joined_page) < 700 or re.search(r"1\s*-\s*[^\n]+;\s*2\s*-\s*", joined_page))
        )
        if is_fig_legend_page:
            pending_figs.append(
                {
                    "type": "figure",
                    "text": f"> [原书第{pno}页图注]\n> " + re.sub(r"\s+", " ", joined_page),
                    "page": pno,
                }
            )
            continue

        paras: list[str] = []
        buf: list[str] = []
        for ln in lines:
            s = ln.strip()
            if not s:
                if buf:
                    paras.append(" ".join(buf))
                    buf = []
                continue
            if HEADING_L1_RE.match(s) or HEADING_L2_RE.match(s):
                if buf:
                    paras.append(" ".join(buf))
                    buf = []
                paras.append("__HEADING__" + s)
                continue
            if buf and buf[-1].endswith("-") and LOWER_START_RE.match(s):
                buf[-1] = buf[-1][:-1] + s
            else:
                buf.append(s)
        if buf:
            paras.append(" ".join(buf))

        for para in paras:
            if para.startswith("__HEADING__"):
                h = para[len("__HEADING__"):].strip()
                lvl = "#" if HEADING_L1_RE.match(h) else "##"
                stream_blocks.append({"type": "heading", "text": f"{lvl} {h}", "page": pno})
                continue

            if (
                stream_blocks
                and stream_blocks[-1]["type"] == "text"
                and not SENT_END_RE.search(stream_blocks[-1]["text"].strip())
                and LOWER_START_RE.match(para)
            ):
                prev = stream_blocks[-1]["text"].rstrip()
                if prev.endswith("-"):
                    stream_blocks[-1]["text"] = prev[:-1] + para
                else:
                    stream_blocks[-1]["text"] = prev + " " + para
            else:
                if pending_figs and (
                    not stream_blocks
                    or stream_blocks[-1]["type"] != "text"
                    or SENT_END_RE.search(stream_blocks[-1]["text"].strip())
                ):
                    stream_blocks.extend(pending_figs)
                    pending_figs = []
                stream_blocks.append({"type": "text", "text": para, "page": pno})

    doc.close()
    if pending_figs:
        stream_blocks.extend(pending_figs)

    full_md = re.sub(r"\n{3,}", "\n\n", "\n\n".join(b["text"].strip() for b in stream_blocks)).strip() + "\n"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(full_md, encoding="utf-8")
    return full_md, len(stream_blocks)


def clean_fb2_to_semantic_md(fb2_path: Path, out_md: Path) -> tuple[str, int]:
    tree = ET.parse(str(fb2_path))
    root = tree.getroot()

    def strip_tag(tag: str) -> str:
        return tag.split("}")[-1]

    parts: list[str] = []
    notes_parts: list[str] = []

    def walk_section(elem, depth: int = 1):
        for child in elem:
            tag = strip_tag(child.tag)
            if tag == "title":
                t = " ".join("".join(child.itertext()).split())
                if t:
                    parts.append("#" * min(depth, 4) + " " + t)
            elif tag == "subtitle":
                t = " ".join("".join(child.itertext()).split())
                if t:
                    parts.append("### " + t)
            elif tag == "epigraph":
                t = " ".join("".join(child.itertext()).split())
                if t:
                    parts.append("> " + t)
            elif tag == "p":
                t = " ".join("".join(child.itertext()).split())
                if t:
                    parts.append(t)
            elif tag == "section":
                walk_section(child, depth + 1)

    def walk_notes_body(body_elem):
        idx = 1
        for child in body_elem:
            if strip_tag(child.tag) != "section":
                continue
            nid = child.attrib.get("id") or str(idx)
            # 收集该注释 section 内的所有段落文本（跳过与 id 重复的纯数字 title）
            ntexts = []
            for sub in child:
                stag = strip_tag(sub.tag)
                if stag == "p":
                    t = " ".join("".join(sub.itertext()).split())
                    if t:
                        ntexts.append(t)
            if ntexts:
                clean_id = re.sub(r"[^0-9A-Za-z_\-]", "", nid) or str(idx)
                notes_parts.append(f"[^{clean_id}]: " + " ".join(ntexts))
                idx += 1

    for body in root:
        if strip_tag(body.tag) == "body":
            bname = (body.attrib.get("name") or "").lower()
            if bname == "notes":
                walk_notes_body(body)
            else:
                walk_section(body, 1)

    all_parts = parts + notes_parts
    full_md = "\n\n".join(all_parts).strip() + "\n"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(full_md, encoding="utf-8")
    return full_md, len(all_parts)


def split_blocks_preserving_fences(md_text: str) -> list[str]:
    lines = md_text.splitlines()
    blocks: list[str] = []
    buf: list[str] = []
    in_fence = False
    fence_marker = ""

    for ln in lines:
        s = ln.strip()
        m_fence = re.match(r"^(`{3,}|~{3,})", s)
        if m_fence:
            if not in_fence:
                in_fence = True
                fence_marker = m_fence.group(1)[0]
            elif s.startswith(fence_marker * 3):
                in_fence = False
            buf.append(ln)
            continue
        if in_fence:
            buf.append(ln)
            continue
        if not s:
            if buf:
                blocks.append("\n".join(buf).strip())
                buf = []
        else:
            buf.append(ln)

    if buf:
        blocks.append("\n".join(buf).strip())
    return [b for b in blocks if b]


def tail_sentences(text: str, count: int = 2, max_chars: int = 360) -> str:
    sents = [s.strip() for s in re.split(r"(?<=[.!?。！？…])\s+", text.strip()) if s.strip()]
    joined = " ".join(sents[-count:]) if sents else text.strip()
    return joined[-max_chars:]


def build_semantic_chunks(md_text: str, chunks_dir: Path, max_chars: int = 2400, force: bool = False) -> list[dict]:
    chunks_dir.mkdir(parents=True, exist_ok=True)
    existing = list(chunks_dir.glob("chunk_*.json"))
    if existing and not force:
        raise FileExistsError(f"切片目录非空（已有 {len(existing)} 个 chunk_*.json），拒绝静默覆盖；如需重建请传 --force 或指定新目录: {chunks_dir}")
    for old in existing:
        old.unlink()

    paras = split_blocks_preserving_fences(md_text)
    raw_chunks: list[dict] = []
    cur: list[str] = []
    cur_len = 0
    curr_chapter = "前言与目录"

    def flush():
        nonlocal cur, cur_len
        if cur:
            raw_chunks.append({"chapter": curr_chapter, "text": "\n\n".join(cur)})
            cur = []
            cur_len = 0

    for p in paras:
        if p.startswith("# "):
            flush()
            curr_chapter = p[2:].strip()
            cur.append(p)
            cur_len = len(p)
            continue
        if cur and cur_len + len(p) + 2 > max_chars:
            flush()
        cur.append(p)
        cur_len += len(p) + 2
    flush()

    meta_list = []
    prev_text = ""
    for i, ch in enumerate(raw_chunks):
        payload = {
            "index": i,
            "chapter": ch["chapter"],
            "chars": len(ch["text"]),
            "prev_context_readonly": tail_sentences(prev_text) if prev_text else "",
            "text": ch["text"],
        }
        out_f = chunks_dir / f"chunk_{i:04d}.json"
        out_f.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        meta_list.append({"index": i, "file": out_f.name, "chapter": ch["chapter"], "chars": payload["chars"]})
        prev_text = ch["text"]

    (chunks_dir / "manifest.json").write_text(
        json.dumps({"total_chunks": len(meta_list), "max_chars": max_chars, "chunks": meta_list}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return meta_list


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 语义底本预处理与切块引擎 (PDF/EPUB/FB2/MD)")
    ap.add_argument("--request", default=None, help="JSON 参数文件（防 Shell 注入，可含 source/out_md/chunks_dir/max_chars）")
    ap.add_argument("--source", default=None, help="底本路径 (.pdf / .epub / .fb2 / .md / .txt)")
    ap.add_argument("--out-md", default=None, help="输出干净语义底本 .md 路径")
    ap.add_argument("--chunks-dir", default=None, help="输出语义切块 JSON 目录（可选）")
    ap.add_argument("--assets-dir", default=None, help="已提取图片目录（可选）")
    ap.add_argument("--caption-map", default=None, help="图注映射 JSON（可选）")
    ap.add_argument("--start-page", type=int, default=1)
    ap.add_argument("--end-page", type=int, default=None)
    ap.add_argument("--max-chars", type=int, default=2400, help="单块最大字符数（默认 2400）")
    ap.add_argument("--force", action="store_true", help="允许覆盖已有切片目录中的 chunk_*.json")
    args = ap.parse_args()

    cfg = {}
    if args.request:
        req_p = Path(args.request).expanduser().resolve()
        if not req_p.is_file():
            print(f"[ERR] 找不到参数文件: {req_p}")
            return 1
        cfg = json.loads(req_p.read_text(encoding="utf-8"))

    source_arg = args.source or cfg.get("source")
    out_md_arg = args.out_md or cfg.get("out_md")
    chunks_arg = args.chunks_dir or cfg.get("chunks_dir")
    assets_arg = args.assets_dir or cfg.get("assets_dir")
    cap_arg = args.caption_map or cfg.get("caption_map")
    max_chars = args.max_chars if args.max_chars != 2400 else int(cfg.get("max_chars", 2400))

    if not source_arg or not out_md_arg:
        print("[ERR] 必须提供 --source 与 --out-md（或在 --request JSON 中指定）")
        return 1

    src = Path(source_arg).expanduser().resolve()
    out_md = Path(out_md_arg).expanduser().resolve()
    if not src.exists():
        print(f"[ERR] 找不到源文件: {src}")
        return 1

    ext = src.suffix.lower()
    if ext == ".pdf":
        md_text, n_blocks = clean_pdf_to_semantic_md(
            src,
            out_md,
            assets_dir=Path(assets_arg).expanduser().resolve() if assets_arg else None,
            caption_map_path=Path(cap_arg).expanduser().resolve() if cap_arg else None,
            start_page=args.start_page,
            end_page=args.end_page,
        )
    elif ext == ".epub":
        md_text, n_blocks = clean_epub_to_semantic_md(src, out_md)
    elif ext == ".fb2":
        md_text, n_blocks = clean_fb2_to_semantic_md(src, out_md)
    elif ext in {".md", ".txt"}:
        md_text = src.read_text(encoding="utf-8", errors="replace")
        md_text = re.sub(r"\r\n?", "\n", md_text)
        md_text = re.sub(r"\n{3,}", "\n\n", md_text).strip() + "\n"
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md_text, encoding="utf-8")
        n_blocks = len(split_blocks_preserving_fences(md_text))
    else:
        print(f"[ERR] 暂不支持的文件格式: {ext}（支持 .pdf / .epub / .fb2 / .md / .txt）")
        return 1

    print(f"[OK] 语义底本已生成: {out_md} ({len(md_text):,} 字符, {n_blocks} 块)")

    if chunks_arg:
        cdir = Path(chunks_arg).expanduser().resolve()
        try:
            chunks = build_semantic_chunks(md_text, cdir, max_chars=max_chars, force=args.force or bool(cfg.get("force", False)))
        except FileExistsError as e:
            print(f"[ERR] {e}")
            return 5
        print(f"[OK] 语义切块完成: {cdir} ({len(chunks)} 块, max_chars={max_chars})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
