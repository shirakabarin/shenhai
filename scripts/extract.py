#!/usr/bin/env python3
"""
PDF/文档提取脚本 - S1阶段

功能：
1. 逐页提取文本 → work/source_pages/page-NNN.txt
2. 拼接全文 → work/source_full.txt
3. 自动识别章边界 → work/source_chNN.txt + chapter_boundaries.json
4. 生成页面清单 → work/inventory.json

支持格式：PDF（EPUB / FB2 / Markdown 请直接使用 scripts/prep.py）。
注：本文件内置的 ocr_page_with_tesseract 为按需辅助工具函数，默认逐页提取不自动调用 OCR。

============================================================
分章正则修复记录：
分章正则原来用子字符串包含判断（如 "Part" in line），在自然语言文本里
必然产生假阳性——例如英文原文里 "Area of Partisan Movement"、"Communist
Party" 都含有 "Part" 子串，被误判为章节标题。用长篇历史专著PDF实测，
这个bug导致只识别出2个"章节"，其中一个命中的实际是索引页
（"Communist Party xxi, 14, 47..." 这种格式一望而知是索引条目，不是标题）。

修复：正则锚定行首（允许前导空白），要求紧跟数字/罗马数字，或者整行强度
足够（全大写、长度短）才采信，不再是任意位置的子串包含。同时加了合理性
自检：章节数相对页数明显偏少时打印警示，不再无条件宣称"识别到N个章节"。

------------------------------------------------------------
2026-09-12 第二轮修复（同一 US-004，验证阶段发现的深层问题）：

用009项目真正的英文原始底本（"01 The Russian Civil War, 1918-1921 - An
Operational..."，616页，21章）重新验证上面这版"修复"时，发现两个新问题：

1. 大小写：该书第2章正文标题是全小写"chapter 2"，原正则只认
   "Chapter|CHAPTER"（首字母大写/全大写），导致漏检。改为 re.IGNORECASE，
   靠"紧跟数字"这个强特征防误报，不再靠大小写防误报。

2. 更根本的问题——PDF文本提取库本身行序不可靠：pypdf.extract_text()
   按PDF内部文本对象的绘制顺序输出文本，不代表版面视觉顺序。实测第5章
   标题页，pypdf 把"chapter 5"这行排到了该页文本流的第28行（正文之后），
   而我们的分章逻辑只看每页前10行，直接漏检。用 pdftotext -layout（poppler-
   utils，按坐标重排，行序可信）独立提取同一页，"chapter 5"正确出现在
   第1行。结论：分章判断的准确性上限被文本提取环节卡死，正则再怎么改都
   救不了行序错乱的输入。
   修复：默认改用 `pdftotext -layout` 逐页提取（_extract_pages_with_pdftotext），
   pypdf 只在系统没装 poppler-utils 时作为兜底，且明确打印警示"这种情况下
   分章结果更不可靠"。

3. 副作用：换用 pdftotext 后，"chapter N"格式正则又在这本书的尾注区命中
   了5次误报——该书每章尾注前会重复一次"Chapter N—副标题"作为分节标记，
   格式是数字后紧跟破折号和副标题挤在同一行，与正文真正的章节标题行
   （数字后直接到行尾，独占一行，副标题另起一行）不同。加了同行后缀过滤：
   数字后面如果不是行尾而是紧跟"—/-/:/："等符号引出的文字，判定为引用式
   提及（目录条目/尾注分节标记），不计入章节列表。

最终验证：21个章节全部按1-21连续识别，无重复、无缺失，且与目录页独立统计
的21条"Chapter N—"条目数量吻合，抽查多章切分内容正确对应各自副标题。

教训：验证一个"看起来合理"的分章结果，不能只看
"数量差不多"，要交叉验证章节号连续性 + 独立信源（目录页条目数、切分内容
抽查）。页数/章节数比例这类阈值型自检永远可能被真实数据的分布反例打脸
（这次88页/章没触发150的阈值，但仍然是7/21的严重漏检）。
============================================================
"""

import sys
import os
import re
import json
import argparse
import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List, Dict, Tuple, Optional

# 分页符：pdftotext 每页之间插入 \f（form feed），比手写正则更可靠
PAGE_BREAK = "\x0c"


def check_dependencies():
    """检查必需的依赖"""
    missing = []

    try:
        import pypdf
    except ImportError:
        missing.append("pypdf")

    # pymupdf是可选的
    try:
        import fitz
        has_pymupdf = True
    except ImportError:
        has_pymupdf = False
        print("警告: pymupdf未安装，页面图片/矢量图统计、字号辅助分章不可用")

    if missing:
        print(f"错误: 缺少必需的依赖: {', '.join(missing)}")
        print("请安装: pip install pypdf --break-system-packages")
        sys.exit(2)

    has_pdftotext = shutil.which("pdftotext") is not None
    if not has_pdftotext:
        print("警告: 系统未安装 pdftotext（poppler-utils）。将回退到 pypdf 提取文本，")
        print("      但 pypdf.extract_text() 的行序按PDF内部对象顺序输出，不代表")
        print("      视觉阅读顺序——曾经实测同一页里，章节标题行被排到了正文之后，")
        print("      导致'只看前N行'的分章判断直接漏检整个章节（真实案例：009项目")
        print("      英文原始底本，见 progress.md）。有条件时请安装 poppler-utils")
        print("      （如 apt install poppler-utils）以获得更可靠的分章结果。")

    return has_pymupdf, has_pdftotext

def calculate_file_hash(file_path: Path) -> str:
    """计算文件SHA256哈希"""
    sha256_hash = hashlib.sha256()
    with open(file_path, "rb") as f:
        for byte_block in iter(lambda: f.read(4096), b""):
            sha256_hash.update(byte_block)
    return sha256_hash.hexdigest()

def _extract_pages_with_pdftotext(pdf_path: Path, total_pages: int) -> List[str]:
    """
    用 pdftotext -layout 逐页提取文本，保持视觉阅读顺序。

    pypdf.extract_text() 按PDF内部文本对象的绘制顺序输出，不代表版面上的
    视觉行序；pdftotext -layout 是按坐标重排的，行序基本可信，章节标题行
    不会被排到正文后面。逐页调用（-f/-l 指定单页范围）而不是一次性提取全书
    再按 \\f 分割，是因为部分PDF在扫描/图版页里可能不产生分页符，逐页调用
    更稳妥。
    """
    pages_text = []
    for page_num in range(1, total_pages + 1):
        result = subprocess.run(
            ["pdftotext", "-layout", "-f", str(page_num), "-l", str(page_num), str(pdf_path), "-"],
            capture_output=True, text=True, timeout=60,
        )
        pages_text.append(result.stdout)
        if (page_num) % 10 == 0:
            print(f"  已处理: {page_num}/{total_pages} 页")
    return pages_text


TESS_LANG_MAP = {
    "ru": "rus", "en": "eng", "pl": "pol", "de": "deu",
    "fr": "fra", "es": "spa", "it": "ita", "fi": "fin",
    "sv": "swe", "ja": "jpn",
}

def find_tessdata_dir() -> Optional[Path]:
    """定位 Tesseract 高精度模型（tessdata_best）目录：优先 TESSDATA_PREFIX，其次标准路径。"""
    candidates = []
    if os.environ.get("TESSDATA_PREFIX"):
        candidates.append(Path(os.environ["TESSDATA_PREFIX"]).expanduser())
    candidates.extend([
        Path("/usr/share/tesseract-ocr/5/tessdata"),
        Path("/usr/share/tessdata"),
    ])
    for c in candidates:
        if c.exists() and any(c.glob("*.traineddata")):
            return c
    return None

def ocr_page_with_tesseract(fitz_page, lang: str, tessdata_dir: Path) -> str:
    """使用 Tesseract OCR 提取扫描页文本（场外援助机制）"""
    tesseract_cmd = shutil.which("tesseract")
    if not tesseract_cmd or not tessdata_dir:
        return ""

    tess_lang = TESS_LANG_MAP.get(lang, "eng")
    # 检查模型是否存在
    if not (tessdata_dir / f"{tess_lang}.traineddata").exists():
        tess_lang = "eng"

    try:
        pix = fitz_page.get_pixmap(dpi=200)
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp_img:
            tmp_path = Path(tmp_img.name)
            pix.save(str(tmp_path))

        cmd = [
            tesseract_cmd,
            str(tmp_path),
            "stdout",
            "-l", tess_lang,
            "--tessdata-dir", str(tessdata_dir),
            "--psm", "3",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
        tmp_path.unlink(missing_ok=True)
        return res.stdout if res.returncode == 0 else ""
    except Exception as e:
        return ""


def extract_pdf_pages(pdf_path: Path, has_pymupdf: bool, has_pdftotext: bool, lang: str = "en") -> Tuple[List[str], List[Dict]]:
    """
    提取PDF每一页的文本

    返回：
    - pages_text: 每页的文本列表
    - pages_info: 每页的元信息（字符数、图片数、页内最大字号等）
    """
    import pypdf

    pages_info = []

    fitz_doc = None
    if has_pymupdf:
        import fitz
        try:
            fitz_doc = fitz.open(pdf_path)
        except Exception:
            fitz_doc = None

    with open(pdf_path, 'rb') as f:
        pdf_reader = pypdf.PdfReader(f)
        total_pages = len(pdf_reader.pages)

    print(f"正在提取PDF内容: 共 {total_pages} 页 (文本提取方式: {'pdftotext -layout（保留视觉行序）' if has_pdftotext else 'pypdf（行序不保证，见 check_dependencies 警告）'})")

    if has_pdftotext:
        pages_text = _extract_pages_with_pdftotext(pdf_path, total_pages)
    else:
        pages_text = []
        with open(pdf_path, 'rb') as f:
            pdf_reader = pypdf.PdfReader(f)
            for page_num in range(total_pages):
                pages_text.append(pdf_reader.pages[page_num].extract_text())
                if (page_num + 1) % 10 == 0:
                    print(f"  已处理: {page_num + 1}/{total_pages} 页")

    for page_num in range(total_pages):
        text = pages_text[page_num]
        info = {
            "page_num": page_num + 1,
            "char_count": len(text),
            "is_likely_blank": len(text.strip()) < 50,  # 少于50字符可能是空白页
        }

        # 如果有pymupdf，获取更详细的信息（图片/矢量图数量 + 本页最大字号，
        # 字号用于分章时的辅助判据：章节标题通常字号明显大于正文）
        if fitz_doc is not None:
            try:
                fitz_page = fitz_doc[page_num]
                images = fitz_page.get_images()
                drawings = fitz_page.get_drawings()
                info["image_count"] = len(images)
                info["drawing_count"] = len(drawings)

                max_size = 0.0
                text_dict = fitz_page.get_text("dict")
                for block in text_dict.get("blocks", []):
                    for line in block.get("lines", []):
                        for span in line.get("spans", []):
                            max_size = max(max_size, span.get("size", 0))
                info["max_font_size"] = round(max_size, 1)
            except Exception:
                info["image_count"] = 0
                info["drawing_count"] = 0
                info["max_font_size"] = 0.0

        pages_info.append(info)

    if fitz_doc is not None:
        fitz_doc.close()

    print(f"✓ 提取完成: {total_pages} 页")
    return pages_text, pages_info


# ============================================================
# 分章：锚定行首 + 强特征，不用任意位置的子串包含判断
# ============================================================

# 每种语言给一组正则：必须匹配到行首（允许前导空白），且后面跟数字
# （阿拉伯数字或罗马数字）或者是全大写/首字母大写的独立短行。
CHAPTER_REGEX = {
    "ru": [
        re.compile(r'^\s*(Глава|ГЛАВА)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Часть|ЧАСТЬ)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "en": [
        re.compile(r'^\s*(Chapter)\s+([IVXLCDM]+|\d+)\b', re.IGNORECASE),
        re.compile(r'^\s*(Part)\s+([IVXLCDM]+|\d+)\b', re.IGNORECASE),
    ],
    "pl": [
        re.compile(r'^\s*(Rozdział)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Część)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "de": [
        re.compile(r'^\s*(Kapitel)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Teil)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "fr": [
        re.compile(r'^\s*(Chapitre)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Partie)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "es": [
        re.compile(r'^\s*(Capítulo|Capitulo)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Parte)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "it": [
        re.compile(r'^\s*(Capitolo)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Parte)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "fi": [
        re.compile(r'^\s*(Luku)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Osa)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "sv": [
        re.compile(r'^\s*(Kapitel)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
        re.compile(r'^\s*(Del)\s+([IVXLCDM]+|\d+)\b', re.UNICODE | re.IGNORECASE),
    ],
    "ja": [
        re.compile(r'^\s*第\s*([0-9０-９一二三四五六七八九十百]+)\s*章', re.UNICODE),
        re.compile(r'^\s*第\s*([0-9０-９一二三四五六七八九十百]+)\s*部', re.UNICODE),
    ],
}

ROMAN_MAP = {'I': 1, 'V': 5, 'X': 10, 'L': 50, 'C': 100, 'D': 500, 'M': 1000}


def roman_to_int(s: str) -> Optional[int]:
    s = s.upper()
    if not s or any(c not in ROMAN_MAP for c in s):
        return None
    total = 0
    prev = 0
    for c in reversed(s):
        v = ROMAN_MAP[c]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total


def parse_chapter_number(num_str: str, fallback: int) -> int:
    if num_str.isdigit():
        return int(num_str)
    roman = roman_to_int(num_str)
    return roman if roman is not None else fallback


def identify_chapter_boundaries(pages_text: List[str], pages_info: List[Dict], lang: str) -> List[Dict]:
    """
    识别章节边界（锚定行首 + 强特征，见模块顶部修复记录）。

    返回章节信息列表，每个元素包含：
    - chapter_num: 章节号
    - title: 章节标题
    - start_page: 起始页码
    - confidence: 置信度 (high/medium/low)
    - needs_human_review: 是否需要人工复核（启发式结果，非结论）
    """
    chapters = []
    regexes = CHAPTER_REGEX.get(lang, CHAPTER_REGEX["en"])

    print(f"\n正在识别章节边界 (语言: {lang})...")

    for page_num, text in enumerate(pages_text, 1):
        lines = text.split('\n')
        page_max_font = pages_info[page_num - 1].get("max_font_size", 0.0) if pages_info else 0.0

        for line in lines[:10]:  # 只看前10行——章节标题通常在页首
            stripped = line.strip()
            if not stripped:
                continue

            for rx in regexes:
                m = rx.match(stripped)
                if not m:
                    continue

                num_str = m.group(2)
                chapter_num = parse_chapter_number(num_str, len(chapters) + 1)

                # 过滤"引用式提及"：真正的正文章节标题行在这本书里是独立一行，
                # 数字后面直接到行尾（如 "chapter 5"）；而目录条目/尾注分节
                # 标记是"Chapter N—副标题"挤在同一行（如 "Chapter 5—The German
                # Occupation..."）。数字后立刻跟破折号/冒号/大量文字，说明这不是
                # 独立的章节起始页，是别处对该章的引用式重复标记。
                # 真实案例：009项目英文原始底本尾注区，每章尾注前重复一次该章
                # 标题作为分节标记，用的正是这种带副标题同行的格式，5次误判
                # 由此产生（见 progress.md）。
                remainder = stripped[m.end():].strip()
                is_bare_heading = remainder == "" or remainder[0] not in "—-:："
                if not is_bare_heading:
                    print(f"  (跳过引用式提及，非章节起点: 页{page_num} \"{stripped[:50]}\")")
                    continue

                # 置信度：字号明显偏大（若有pymupdf数据）→ high；
                # 否则纯文本正则匹配到 → medium（不是结论，标注需人工复核）。
                confidence = "medium"
                if page_max_font and page_max_font >= 14:
                    confidence = "high"

                chapters.append({
                    "chapter_num": chapter_num,
                    "title": stripped,
                    "start_page": page_num,
                    "confidence": confidence,
                    "needs_human_review": True,
                })
                print(f"  发现章节: 第{chapter_num}章 (页 {page_num}): {stripped[:50]}")
                break
            else:
                continue
            break

    total_pages = len(pages_text)

    if not chapters:
        print("  警告: 未识别到章节标记，将整本书作为单一章节")
        chapters.append({
            "chapter_num": 1,
            "title": "全书",
            "start_page": 1,
            "confidence": "low",
            "needs_human_review": True,
        })
    else:
        print(f"✓ 识别到 {len(chapters)} 个章节（启发式结果，非结论，须人工复核 needs_human_review 标注的项）")

        # 合理性自检：不能替代人工判断，但至少不要在明显不合理时保持沉默。
        # 两个互相独立的信号，任一触发就警示——单靠页数比例阈值曾经在真实
        # 数据上失手（616页/7章=88页/章，没到150的阈值，但实际是漏检了
        # 14个章节：正则大小写不匹配导致，见 progress.md）。
        pages_per_chapter = total_pages / len(chapters)
        if pages_per_chapter > 150:
            print(f"  ⚠ 警示: 平均每章 {pages_per_chapter:.0f} 页，相对 {total_pages} 页总量明显偏少，"
                  f"很可能存在漏检（正则未覆盖该书的标题格式，例如使用了图版/特殊章节名）。"
                  f"不要把这个结果当作分章已完成，S2通读阶段必须人工核实全书结构。")
        if len(chapters) == 1 and total_pages > 30:
            print(f"  ⚠ 警示: {total_pages} 页的书只识别到1个章节，几乎肯定是漏检，不是真的只有一章。")

        # 信号2：识别到的章节号是否连续。真实书籍的章节号几乎总是连续
        # 序列（1,2,3...），跳跃（比如1,1,4,8,9,15,17）或有重复几乎总是
        # 漏检或误检的证据，且这个信号不依赖任何猜测的页数阈值。
        nums = [c["chapter_num"] for c in chapters]
        if len(set(nums)) != len(nums):
            print(f"  ⚠ 警示: 识别到的章节号有重复 {nums}，说明存在同一章被多次命中"
                  f"（例如目录页和正文标题页都被当成了章节起点），需要人工核对。")
        expected_span = max(nums) - min(nums) + 1 if nums else 0
        if expected_span > len(set(nums)):
            missing = sorted(set(range(min(nums), max(nums) + 1)) - set(nums))
            print(f"  ⚠ 警示: 章节号不连续，缺失 {missing}，"
                  f"在 {min(nums)}~{max(nums)} 范围内应有 {expected_span} 章但只识别到 {len(set(nums))} 个，"
                  f"几乎可以肯定是漏检（例如标题大小写/字体格式不统一），不要当作分章已完成。")

    return chapters

def save_pages(pages_text: List[str], output_dir: Path):
    """保存逐页文本"""
    pages_dir = output_dir / "work" / "source_pages"
    pages_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n正在保存逐页文本...")
    for page_num, text in enumerate(pages_text, 1):
        page_file = pages_dir / f"page-{page_num:03d}.txt"
        with open(page_file, 'w', encoding='utf-8') as f:
            f.write(text)

    print(f"✓ 已保存 {len(pages_text)} 个页面文件到 {pages_dir}")

def save_full_text(pages_text: List[str], output_dir: Path):
    """保存全文"""
    full_text_file = output_dir / "work" / "source_full.txt"
    with open(full_text_file, 'w', encoding='utf-8') as f:
        f.write('\n\n'.join(pages_text))

    print(f"✓ 已保存全文到 {full_text_file}")

def save_chapters(pages_text: List[str], chapters: List[Dict], output_dir: Path):
    """按章节保存"""
    work_dir = output_dir / "work"

    print(f"\n正在按章节保存...")
    for i, chapter in enumerate(chapters):
        start_page = chapter["start_page"] - 1  # 转为0-based索引
        end_page = chapters[i + 1]["start_page"] - 1 if i + 1 < len(chapters) else len(pages_text)

        chapter_text = '\n\n'.join(pages_text[start_page:end_page])
        chapter_file = work_dir / f"source_ch{chapter['chapter_num']:02d}.txt"

        with open(chapter_file, 'w', encoding='utf-8') as f:
            f.write(chapter_text)

        print(f"  第{chapter['chapter_num']}章: {chapter_file.name}")

    print(f"✓ 已保存 {len(chapters)} 个章节文件")

def save_inventory(source_file: Path, pages_info: List[Dict], chapters: List[Dict], output_dir: Path):
    """保存清单文件"""
    inventory = {
        "source_file": str(source_file.absolute()),
        "source_hash": calculate_file_hash(source_file),
        "total_pages": len(pages_info),
        "total_chars": sum(p["char_count"] for p in pages_info),
        "pages": pages_info,
        "chapters": chapters,
    }

    inventory_file = output_dir / "work" / "inventory.json"
    with open(inventory_file, 'w', encoding='utf-8') as f:
        json.dump(inventory, f, ensure_ascii=False, indent=2)

    print(f"✓ 已保存清单文件到 {inventory_file}")

def detect_language(pages_text: List[str]) -> str:
    """
    基于样本文本自动检测语种。
    支持：ru, ja, pl, de, fr, es, it, fi, sv, en。
    """
    samples = []
    for text in pages_text:
        if len(text.strip()) > 80:
            samples.append(text)
        if len(samples) >= 30:
            break
    sample_text = "\n".join(samples) if samples else "\n".join(pages_text)

    # 1. 日语（假名）
    if len(re.findall(r'[\u3040-\u309F\u30A0-\u30FF]', sample_text)) > 40:
        return "ja"

    # 2. 俄语/西里尔字母
    if len(re.findall(r'[\u0400-\u04FF]', sample_text)) > 80:
        return "ru"

    # 3. 波兰语特征
    if len(re.findall(r'[ąćęłńśźżĄĆĘŁŃŚŹŻ]', sample_text)) > 25:
        return "pl"

    # 4. 芬兰语特征（无德语ß，高频ä/ö及格词尾特征）
    fi_hits = len(re.findall(r'\b(ja|on|ei|oli|että|mutta|kun|kuin|myös|hän)\b', sample_text, re.IGNORECASE))
    fi_umlaut = len(re.findall(r'[äöÄÖ]', sample_text))
    de_beta = len(re.findall(r'[ß]', sample_text))
    if fi_hits > 20 and fi_umlaut > 40 and de_beta == 0:
        return "fi"

    # 5. 德语特征（ß或冠词der/die/das/und结合变音）
    de_hits = len(re.findall(r'\b(der|die|das|und|ist|nicht|in|den|von|zu|mit|sich|des)\b', sample_text, re.IGNORECASE))
    if de_beta > 3 or (de_hits > 30 and len(re.findall(r'[äöüÄÖÜ]', sample_text)) > 15):
        return "de"

    # 6. 法语特征（重音符及le/la/les/dans/une）
    fr_hits = len(re.findall(r'\b(le|la|les|et|est|dans|une|des|du|qui|que|pour|par|sur)\b', sample_text, re.IGNORECASE))
    fr_chars = len(re.findall(r'[éèêëàâùûçœæÉÈÊËÀÂÙÛÇ]', sample_text))
    if fr_chars > 25 and fr_hits > 25:
        return "fr"

    # 7. 西班牙语特征（á/é/í/ó/ú/ñ及el/los/las/en）
    es_hits = len(re.findall(r'\b(el|los|las|en|que|por|con|para|como|pero|más|este)\b', sample_text, re.IGNORECASE))
    es_chars = len(re.findall(r'[áéíóúñ¿¡ÁÉÍÓÚÑ]', sample_text))
    if es_chars > 15 and es_hits > 25:
        return "es"

    # 8. 意大利语特征（il/gli/di/che/per/non/si）
    it_hits = len(re.findall(r'\b(il|gli|di|che|per|non|si|della|degli|sono|questo|anche)\b', sample_text, re.IGNORECASE))
    if it_hits > 30:
        return "it"

    # 9. 瑞典语特征（å及och/att/det/på/är）
    sv_hits = len(re.findall(r'\b(och|att|det|på|är|ett|som|av|för|inte|till|med)\b', sample_text, re.IGNORECASE))
    if len(re.findall(r'[åÅ]', sample_text)) > 10 and sv_hits > 20:
        return "sv"

    # 默认兜底：英语
    return "en"


def save_markdown_files(pages_text: List[str], chapters: List[Dict], output_dir: Path, book_title: str):
    """
    保存为结构化的 Markdown 文件（供 AI Agent 全自动分析与翻译）：
    1. work/source_full.md: 全书完整 Markdown，包含章节层级与页面回溯标记
    2. work/chapters/source_chNN.md: 按章分块 Markdown，供 Agent 批量推进翻译
    """
    work_dir = output_dir / "work"
    chapters_dir = work_dir / "chapters"
    chapters_dir.mkdir(parents=True, exist_ok=True)

    full_md_lines = [f"# {book_title}\n"]

    print("\n正在生成结构化 Markdown 文件 (供 AI Agent 翻译)...")

    for i, chapter in enumerate(chapters):
        ch_num = chapter["chapter_num"]
        ch_title = chapter["title"]
        start_page = chapter["start_page"] - 1
        end_page = chapters[i + 1]["start_page"] - 1 if i + 1 < len(chapters) else len(pages_text)

        ch_md_lines = [f"## {ch_title}\n"]

        for p_idx in range(start_page, end_page):
            p_num = p_idx + 1
            raw_text = pages_text[p_idx].strip()
            # 插入页面回溯标记（施工期标记，成书阶段会自动清除）
            page_banner = f"\n<!-- P{p_num:03d} -->\n"
            ch_md_lines.append(page_banner)
            if raw_text:
                ch_md_lines.append(raw_text + "\n")

        ch_content = "\n".join(ch_md_lines)
        ch_file = chapters_dir / f"source_ch{ch_num:02d}.md"
        with open(ch_file, "w", encoding="utf-8") as f:
            f.write(ch_content)

        full_md_lines.append(ch_content)

    full_md_file = work_dir / "source_full.md"
    with open(full_md_file, "w", encoding="utf-8") as f:
        f.write("\n".join(full_md_lines))

    print(f"✓ 已生成全书 Markdown: {full_md_file}")
    print(f"✓ 已生成 {len(chapters)} 个章节分块 Markdown 到 {chapters_dir}")


def save_chapter_boundaries(chapters: List[Dict], output_dir: Path):
    """保存章节边界"""
    boundaries_file = output_dir / "work" / "chapter_boundaries.json"
    with open(boundaries_file, 'w', encoding='utf-8') as f:
        json.dump(chapters, f, ensure_ascii=False, indent=2)

    print(f"✓ 已保存章节边界到 {boundaries_file}")

def main():
    parser = argparse.ArgumentParser(description="书籍翻译流水线 - 提取脚本 (S1)")
    parser.add_argument("--source", required=True, help="源 PDF 文件路径（EPUB/FB2/MD 请使用 prep.py）")
    parser.add_argument("--root", required=True, help="项目根目录")
    parser.add_argument("--lang", default="auto", choices=["auto", "ru", "en", "pl", "de", "fr", "es", "it", "fi", "sv", "ja"], help="语种 (默认 auto 自动检测)")
    parser.add_argument("--book-title", default=None, help="书名 (默认取源文件名)")
    parser.add_argument("--dry-run", action="store_true", help="只输出计划，不写文件")

    args = parser.parse_args()

    source_file = Path(args.source)
    root_dir = Path(args.root)
    book_title = args.book_title or source_file.stem

    # 检查源文件
    if not source_file.exists():
        print(f"错误: 源文件不存在: {source_file}")
        sys.exit(3)

    # 检查依赖
    has_pymupdf, has_pdftotext = check_dependencies()

    print("=" * 60)
    print("书籍翻译流水线 - 提取脚本 (S1)")
    print("=" * 60)
    print(f"源文件: {source_file}")
    print(f"项目目录: {root_dir}")
    print(f"指定语种: {args.lang}")
    print(f"书名: {book_title}")
    print("=" * 60)
    print()

    if args.dry_run:
        print("【演习模式】不会实际写入文件")
        print()

    # 提取PDF内容（初次提取）
    if source_file.suffix.lower() == '.pdf':
        pages_text, pages_info = extract_pdf_pages(source_file, has_pymupdf, has_pdftotext, lang="en")
    else:
        print(f"错误: 暂不支持的文件格式: {source_file.suffix}")
        print("目前只支持: .pdf")
        sys.exit(1)

    # 自动语种判定
    detected_lang = args.lang
    if detected_lang == "auto":
        detected_lang = detect_language(pages_text)
        print(f"\n[自动识别] 底本主要语种: {detected_lang}")
    else:
        print(f"\n[用户指定] 底本主要语种: {detected_lang}")

    # 识别章节边界
    chapters = identify_chapter_boundaries(pages_text, pages_info, detected_lang)

    if args.dry_run:
        print("\n【演习模式】完成，未写入任何文件")
        sys.exit(0)

    # 创建work目录
    work_dir = root_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)

    # 保存结果
    save_pages(pages_text, root_dir)
    save_full_text(pages_text, root_dir)
    save_chapters(pages_text, chapters, root_dir)
    save_markdown_files(pages_text, chapters, root_dir, book_title)
    save_inventory(source_file, pages_info, chapters, root_dir)
    save_chapter_boundaries(chapters, root_dir)

    print("\n" + "=" * 60)
    print("✓ 提取完成!")
    print("=" * 60)
    print(f"总页数: {len(pages_text)}")
    print(f"总字符数: {sum(p['char_count'] for p in pages_info):,}")
    print(f"底本语种: {detected_lang}")
    print(f"章节数: {len(chapters)}")
    print("已生成 Markdown: work/source_full.md 及 work/chapters/source_chNN.md")
    print()
    print("下一步: Agent 推进翻译 (source_chNN.md -> 正文/NN_第N章.md)")
    print()

    return 0

if __name__ == "__main__":
    sys.exit(main())
