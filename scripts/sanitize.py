#!/usr/bin/env python3
"""
Reusable anti-attribution & metadata sanitizer for publishing PDFs and EPUBs.
- PDF: strips Creator, Producer, CreationDate, ModDate, Keywords (e.g. archive.org),
  Trapped, and raw XMP XML; keeps clean Title/Author, 100% text layer & bookmarks.
- EPUB: strips XHTML generator="pandoc", OPF ZLIB-ID/calibre/Sigil tags,
  PNG tEXt/iTXt/zTXt/eXIf/tIME (e.g. Matplotlib), JPEG EXIF/XMP/Photoshop/COM,
  and normalizes ZIP entry timestamps while keeping valid EPUB mimetype structure.
"""
import argparse, os, re, struct, zipfile
from pathlib import Path
import pymupdf as fitz


def strip_png_meta_bytes(data: bytes) -> bytes:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data
    out = bytearray(data[:8])
    pos = 8
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos+4])[0]
        ctype = data[pos+4:pos+8]
        end = pos + 12 + length
        if end > len(data):
            return data
        if ctype not in (b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"tIME"):
            out.extend(data[pos:end])
        pos = end
    return bytes(out)


def strip_jpeg_meta_bytes(data: bytes) -> bytes:
    if not data.startswith(b"\xff\xd8"):
        return data
    out = bytearray(b"\xff\xd8")
    pos = 2
    n = len(data)
    while pos < n:
        if data[pos] != 0xFF:
            out.extend(data[pos:])
            break
        marker = data[pos+1]
        if marker == 0xDA:  # Start of Scan
            out.extend(data[pos:])
            break
        if marker in (0xD8, 0xD9) or (0xD0 <= marker <= 0xD7):
            out.extend(data[pos:pos+2])
            pos += 2
            continue
        if pos + 4 > n:
            out.extend(data[pos:])
            break
        seglen = struct.unpack(">H", data[pos+2:pos+4])[0]
        seg_end = pos + 2 + seglen
        if seg_end > n:
            out.extend(data[pos:])
            break
        if marker in (0xE1, 0xEC, 0xED, 0xFE):
            pass
        else:
            out.extend(data[pos:seg_end])
        pos = seg_end
    return bytes(out)


def sanitize_pdf(path: Path, title: str | None = None, author: str | None = None,
                 subject: str = "", keywords: str = "") -> dict:
    doc = fitz.open(path)
    old = doc.metadata or {}
    clean_title = title if title is not None else (old.get("title") or path.stem).strip()
    clean_author = author if author is not None else (old.get("author") or "").strip()
    doc.del_xml_metadata()
    doc.set_metadata({
        "title": clean_title,
        "author": clean_author,
        "subject": subject,
        "keywords": keywords,
        "creator": "",
        "producer": "",
        "creationDate": "",
        "modDate": "",
        "trapped": "",
    })
    pages = len(doc)
    toc_len = len(doc.get_toc())
    tmp = path.with_suffix(".san.tmp.pdf")
    doc.save(tmp, garbage=3, deflate=True)
    doc.close()
    os.replace(tmp, path)
    return {"pages": pages, "toc": toc_len, "size_mb": round(path.stat().st_size / 1024 / 1024, 2)}


GENERATOR_META_RE = re.compile(
    r"""<meta\b[^>]*\bname\s*=\s*["']generator["'][^>]*/?>\s*""", re.I
)
OPF_DROP_PATTERNS = [
    re.compile(r"""<dc:identifier\b[^>]*(?:zlib|z-lib)[^>]*>.*?</dc:identifier>\s*""", re.I | re.S),
    re.compile(r"""<meta\b[^>]*(?:calibre:|Sigil\s+version|name\s*=\s*["']generator["'])[^>]*(?:/>|>.*?</meta>)\s*""", re.I | re.S),
]


def sanitize_epub(path: Path) -> dict:
    stats = {"xhtml_cleaned": 0, "opf_cleaned": 0, "imgs_cleaned": 0}
    tmp = path.with_suffix(".san.tmp.epub")
    fixed_dt = (2025, 1, 1, 0, 0, 0)
    with zipfile.ZipFile(path, "r") as zin:
        names = zin.namelist()
        # Ensure mimetype comes first
        ordered = []
        if "mimetype" in names:
            ordered.append("mimetype")
        for n in names:
            if n != "mimetype":
                ordered.append(n)
        with zipfile.ZipFile(tmp, "w") as zout:
            zout.comment = b""
            for name in ordered:
                data = zin.read(name)
                low = name.lower()
                if low.endswith((".xhtml", ".html", ".htm")):
                    txt = data.decode("utf-8", errors="replace")
                    new_txt = GENERATOR_META_RE.sub("", txt)
                    if new_txt != txt:
                        stats["xhtml_cleaned"] += 1
                        data = new_txt.encode("utf-8")
                elif low.endswith(".opf"):
                    txt = data.decode("utf-8", errors="replace")
                    new_txt = txt
                    for pat in OPF_DROP_PATTERNS:
                        new_txt = pat.sub("", new_txt)
                    # Staticize exact second timestamps in dcterms:modified / dc:date if 2026 build timestamp
                    new_txt = re.sub(
                        r"(<meta\b[^>]*property=['\"]dcterms:modified['\"][^>]*>)[^<]+(</meta>)",
                        r"\g<1>2025-01-01T00:00:00Z\g<2>",
                        new_txt, flags=re.I
                    )
                    new_txt = re.sub(
                        r"(<dc:date\b[^>]*>)2026-[^<]+(</dc:date>)",
                        r"\g<1>2025-01-01\g<2>",
                        new_txt, flags=re.I
                    )
                    if new_txt != txt:
                        stats["opf_cleaned"] += 1
                        data = new_txt.encode("utf-8")
                elif low.endswith(".png"):
                    new_data = strip_png_meta_bytes(data)
                    if len(new_data) != len(data):
                        stats["imgs_cleaned"] += 1
                        data = new_data
                elif low.endswith((".jpg", ".jpeg")):
                    new_data = strip_jpeg_meta_bytes(data)
                    if len(new_data) != len(data):
                        stats["imgs_cleaned"] += 1
                        data = new_data

                zi = zipfile.ZipInfo(filename=name, date_time=fixed_dt)
                zi.compress_type = zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED
                zout.writestr(zi, data)
    os.replace(tmp, path)
    stats["size_mb"] = round(path.stat().st_size / 1024 / 1024, 2)
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("targets", nargs="+", help="Files or directories to sanitize")
    args = ap.parse_args()
    for t in args.targets:
        p = Path(t)
        files = [p] if p.is_file() else sorted(f for f in p.rglob("*") if f.is_file())
        for f in files:
            ext = f.suffix.lower()
            if ext == ".pdf":
                res = sanitize_pdf(f)
                print(f"[PDF ] {f.name}: {res}")
            elif ext == ".epub":
                res = sanitize_epub(f)
                print(f"[EPUB] {f.name}: {res}")


if __name__ == "__main__":
    main()
