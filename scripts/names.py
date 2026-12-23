# -*- coding: utf-8 -*-
"""S3 全书专名候选提取

依 shenhai-cn §1.1：专名提取必须一次扫全书，不得分阶段。
歧义预警（同名书、同姓不同人、字形近似地名、译名一字之差的机构）
只有全书扫描才能发现。

用法：
    python names.py --root "<项目目录>" --lang ru
    python names.py --root "<项目目录>" --lang ru --top 200

输出：<root>/work/name_candidates.json

本脚本只提取候选，不定名。定名在 S4，依 shenhai-cn §4.8 顺序。

============================================================
实测修复记录：

本脚本此前从未真正执行过。用009项目真实英文原始底本（616页军事史著作，
21章）首次跑通，暴露并修复：

1. 致命bug：ORG_RE 的外层是非捕获组 (?:...)，但 collect() 里对匹配结果
   调用 m.group(1)，必然 IndexError，一次都没跑通过。改外层为捕获组。
2. 高频候选被军事/建制通用词占满：CAP_LATIN_RE 只要求首字母大写就收，
   而英语军事文献里 "Army"、"Division"、"General"、"Front" 这类通用词
   出现频次远高于真正的人名/地名，把 --top 截断后的候选窗口挤满，导致
   出现频次没那么高但同样重要的人物（如本书中的 Trotsky、Tukhachevskii）
   被挤出候选表之外。加了一批常见军事/建制停用词缓解，但这只是治标：
   **根本问题是 CAP_LATIN_RE 本身过于宽松，任何首字母大写词都会被收
   （包括句首词、形容词如"Polish"、方位词如"Western"、连接副词如
   "However"），停用词表不可能穷尽这类词，只能不断打补丁。**
   接手者如果发现某本书的候选表仍然充斥非专名的大写词，属于已知局限，
   不是新bug，正确做法是继续往停用词表加这本书特有的高频通用词，而不
   是重写正则去区分"这是人名"还是"这是句首的普通词"（自然语言处理这个
   问题的正确方案是词性标注/NER 模型，正则做不到，超出本脚本的设计范围
   ——本脚本定位是"给人工/agent复核提供候选，不是自动判定"，shenhai-cn
   §1.1 本身也只要求"候选"，不要求候选表零噪声）。
3. 字形近似误报：原逻辑把"Operations/Operation"、"States/State"这类规则
   英语单复数/所有格变化也当成"字形近似"警示，是同一个词的语法变化，不是
   不同实体撞车。加了 _is_plural_or_possessive_variant 过滤单纯加
   s/'s/es 的情况，从352条误报降到256条；仍有派生词（America/American）
   和复数+所有格叠加（Operation's/Operations）等残留噪声未处理，同样是
   治标不治本，人工/agent复核时仍需要跳过明显的语法变化项。
============================================================
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ---------------------------------------------------------------- 抽取规则

# 全大写多词串（机构、缩写）
# 修复记录：外层原来是非捕获组(?:...)，但下方 collect()
# 里对匹配结果调用 m.group(1)——从未真正执行过，IndexError: no such group，
# 说明这个正则自写出以来就没跑通过一次。改外层为捕获组。
ORG_RE = re.compile(r"\b([A-ZА-ЯЁ][A-ZА-ЯЁ\-]{1,}(?:\s+[A-ZА-ЯЁ][A-ZА-ЯЁ\-]{0,}){1,5})\b")

# 首字母大写的人名/地名串（拉丁）
CAP_LATIN_RE = re.compile(
    r"\b([A-Z][a-zà-öø-ÿ'’\-]{1,}(?:\s+(?:de|van|von|di|da|la|le|del|der|dos|du)\s+)?"
    r"(?:[A-Z][a-zà-öø-ÿ'’\-]{1,}){0,3})\b"
)

# 西里尔人名串（含父称）
CAP_CYR_RE = re.compile(r"\b([А-ЯЁ][а-яё\-]{1,}(?:\s+[А-ЯЁ][а-яё\-]{1,}){0,3})\b")

# 缩写：连续大写字母 2-8 位
ABBR_RE = re.compile(r"\b([A-ZА-ЯЁ]{2,8})\b")

# 括号内的原文（可能是缩写展开）
PAREN_ORIG_RE = re.compile(r"[（(]([^）)]{2,80})[）)]")

# 机构后缀（多语种）
ORG_SUFFIX = (
    "部|局|委|会|院|署|厅|处|司|团|军|师|旅|联队|委员会|总局|人民委员部",
)

# 军衔/职级（多语种）
RANKS = {
    "ru": ["генерал", "полковник", "майор", "капитан", "лейтенант", "командарм",
           "комдив", "комкор", "маршал", "адмирал", "прапорщик", "поручик"],
    "en": ["general", "colonel", "major", "captain", "lieutenant", "marshal",
           "admiral", "sergeant", "corporal", "commander", "brigadier"],
    "pl": ["generał", "pułkownik", "major", "kapitan", "porucznik", "marszałek"],
    "de": ["general", "oberst", "major", "hauptmann", "leutnant", "feldmarschall"],
}

# 停用词：这些大写词不是专名
STOPWORDS = {
    # 英语
    "The", "This", "That", "These", "Those", "Chapter", "Part", "Volume", "Page",
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December", "Monday", "Tuesday",
    "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "No", "And", "But",
    "For", "Not", "With", "From", "When", "Where", "What", "Which", "Who",
    # 俄语
    "Глава", "Часть", "Том", "Страница", "Январь", "Февраль", "Март", "Апрель",
    "Май", "Июнь", "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
    "Но", "И", "Он", "Она", "Они", "Это", "Что", "Как", "Когда", "Где",
    # 波兰语
    "Rozdział", "Część", "Tom", "Styczeń", "Luty", "Marzec", "Kwiecień",
    "Maj", "Czerwiec", "Lipiec", "Sierpień", "Wrzesień", "Październik",
    "Listopad", "Grudzień",
    # 德语
    "Kapitel", "Teil", "Band", "Januar", "Februar", "März", "Juni", "Juli",
    "Oktober", "Dezember", "Aber", "Und", "Oder", "Das", "Der", "Die",
}

# 实测新增：
# 用长篇英文军事史底本实测，人名/地名候选前150条几乎
# 被"Army""Division""Rifle""General""Front"这类军事编制/通用职级词占满，
# 导致真正的历史人物（Trotsky、Tukhachevskii）出现频次不够高、被挤出候选
# 窗口之外——这类词首字母大写只是英语军事文献的书写惯例，本身不是专名，
# 混进候选表会稀释--top截断后的有效信息量，违背shenhai-cn §1.1"一次扫
# 全书不遗漏"的本意（遗漏不是因为没扫到，是因为扫到的噪声把真信号挤掉了）。
# 这组词是"通用军事/建制/机构类常见首字母大写词"，不区分语种（英文原始
# 底本最常见，但同类问题在其他语种下也可能出现，保留在同一停用词集里）。
GENERIC_MILITARY_TERMS = {
    "Army", "Army’s", "Division", "Division’s", "Front", "Front’s", "Rifle",
    "Cavalry", "River", "General", "Corps", "Corps’", "Brigade", "Regiment",
    "Battalion", "Infantry", "Command", "Command’s", "Group", "Sector",
    "Editor’s", "Editors’", "Note", "Notes", "Whites", "Reds", "White’s",
    "Red’s", "Soviet", "Soviets", "Thus", "However", "Meanwhile", "Therefore",
}
STOPWORDS |= GENERIC_MILITARY_TERMS

# 易混项扫描关键词（shenhai-cn §1.4）
CONFUSABLE_HINTS = [
    "编号或代号相同而实体不同",
    "译名音近仅一字之差",
    "同姓不同人",
    "同名不同地",
    "同一实体多名称（改名、化名、正式名与俗称）",
    "缩写撞车",
    "原文字形近似",
]


# ---------------------------------------------------------------- 工具

def load_texts(root: Path) -> tuple[str, dict[str, str]]:
    """读全文与分章文本（优先 source_full.txt，其次兼容 prep.py 生成的语义底本 .md）。"""
    work = root / "work"
    full_p = work / "source_full.txt"
    if not full_p.is_file():
        semantic_candidates = sorted(work.glob("*semantic*.md")) + sorted(work.glob("_底本*.md"))
        if semantic_candidates:
            full_p = semantic_candidates[0]
        else:
            print(f"[ERR] 找不到 {full_p} 或语义底本 .md")
            print("      请先跑 scripts/prep.py 或 scripts/extract.py。")
            raise SystemExit(3)
    full = full_p.read_text(encoding="utf-8", errors="replace")
    chapters: dict[str, str] = {}
    for p in sorted(work.glob("source_ch*.txt")):
        chapters[p.stem] = p.read_text(encoding="utf-8", errors="replace")
    return full, chapters


def detect_lang_auto(text: str) -> str:
    sample = text[:50000]
    cyr = len(re.findall(r"[А-Яа-яЁё]", sample))
    lat = len(re.findall(r"[A-Za-z]", sample))
    if cyr > lat and cyr > 100:
        return "ru"
    if re.search(r"[äöüßÄÖÜ]", sample) and len(re.findall(r"\b(?:und|der|die|das|von)\b", sample, re.I)) > 15:
        return "de"
    if re.search(r"[ąćęłńóśźżĄĆĘŁŃÓŚŹŻ]", sample):
        return "pl"
    return "en"


def clean_candidate(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" .,;:·—–-—'\"()[]{}«»“”‘’")
    return s


def is_noise(s: str) -> bool:
    if not s or len(s) < 3:
        return True
    if s in STOPWORDS:
        return True
    parts = s.split()
    if all(p in STOPWORDS for p in parts):
        return True
    # 纯数字/罗马数字
    if re.fullmatch(r"[IVXLCDM]+|\d+", s):
        return True
    # 全部单词都极短
    if all(len(p) <= 1 for p in parts):
        return True
    return False


def collect(text: str, lang: str) -> dict[str, Counter]:
    """从一段文本抽取各类候选。"""
    buckets: dict[str, Counter] = {
        "persons_places_latin": Counter(),
        "persons_places_cyrillic": Counter(),
        "orgs_upper": Counter(),
        "abbreviations": Counter(),
        "ranks": Counter(),
        "paren_originals": Counter(),
    }

    for m in CAP_LATIN_RE.finditer(text):
        c = clean_candidate(m.group(1))
        if not is_noise(c) and len(c) >= 4:
            buckets["persons_places_latin"][c] += 1

    for m in CAP_CYR_RE.finditer(text):
        c = clean_candidate(m.group(1))
        if not is_noise(c) and len(c) >= 4:
            buckets["persons_places_cyrillic"][c] += 1

    for m in ORG_RE.finditer(text):
        c = clean_candidate(m.group(1))
        if not is_noise(c) and len(c) >= 4:
            buckets["orgs_upper"][c] += 1

    for m in ABBR_RE.finditer(text):
        c = m.group(1)
        if 2 <= len(c) <= 8 and c not in STOPWORDS:
            buckets["abbreviations"][c] += 1

    low = text.lower()
    for r in RANKS.get(lang, []) + RANKS["en"]:
        n = low.count(r.lower() + " ")
        if n:
            buckets["ranks"][r] += n

    for m in PAREN_ORIG_RE.finditer(text):
        c = clean_candidate(m.group(1))
        if 2 <= len(c) <= 80 and re.search(r"[A-Za-zА-Яа-я]", c):
            buckets["paren_originals"][c] += 1

    return buckets


def find_confusables(persons: Counter) -> list[dict]:
    """易混项扫描：译名音近、同姓、字形近似。"""
    findings = []

    # 同姓（拉丁/西里尔多词名的末词相同）
    by_surname: dict[str, list[str]] = defaultdict(list)
    for name, _ in persons.items():
        parts = name.split()
        if len(parts) >= 2:
            by_surname[parts[-1]].append(name)
    for surname, names in by_surname.items():
        if len(names) >= 2:
            findings.append({
                "type": "同姓不同人",
                "key": surname,
                "members": sorted(names),
                "action": "确认是否同一人；非同一人须在词汇表 §七 列出区分依据",
            })

    # 字形近似（长度差 ≤1，编辑距离 1）
    # 实测修复：原逻辑对
    # "Operations/Operation"、"States/State"这类规则性英语单复数/所有格
    # 变化（加 s / 's）也会判定为"字形近似"，混进易混项列表——这不是不同
    # 实体的音近撞车，是同一个词的语法形式变化，人工复核时纯属噪声。
    # 加一个跳过规则：较长者去掉末尾 s/'s/'s 后如果等于较短者，就是规则
    # 复数/所有格，不算字形近似。
    names = [n for n, _ in persons.items() if len(n) >= 5]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if abs(len(a) - len(b)) > 1 or a[0].lower() != b[0].lower():
                continue
            if _is_plural_or_possessive_variant(a, b):
                continue
            if _edit_distance_1(a.lower(), b.lower()):
                findings.append({
                    "type": "原文字形近似",
                    "key": f"{a} / {b}",
                    "members": [a, b],
                    "action": "确认是否同一实体；不同实体须在词汇表 §七 列出",
                })

    # 缩写撞车
    return findings


def _is_plural_or_possessive_variant(a: str, b: str) -> bool:
    """判断 a/b 是否只是规则性英语单复数或所有格变化（同一个词，非易混项）。"""
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    longer_lower = longer.lower()
    shorter_lower = shorter.lower()
    for suffix in ("’s", "'s", "s", "es"):
        if longer_lower.endswith(suffix) and longer_lower[: -len(suffix)] == shorter_lower:
            return True
    return False


def _edit_distance_1(a: str, b: str) -> bool:
    if a == b:
        return False
    if len(a) == len(b):
        return sum(1 for x, y in zip(a, b) if x != y) == 1
    if len(a) + 1 == len(b):
        a, b = b, a
    for i in range(len(a)):
        if a[:i] + a[i + 1:] == b:
            return True
    return False


def detect_abbr_collisions(abbrs: Counter, threshold: int = 3) -> list[dict]:
    """缩写撞车：同一缩写在原文中出现，但可能指多个实体。"""
    out = []
    for a, n in abbrs.items():
        if n >= threshold and len(a) >= 2:
            out.append({
                "type": "缩写撞车候选",
                "key": a,
                "occurrences": n,
                "action": "核对原文首次定义；若指多个实体，须在词汇表 §五 分列并在 §七 预警",
            })
    return out


# ---------------------------------------------------------------- 主流程

def main() -> int:
    ap = argparse.ArgumentParser(description="S3 全书专名候选提取")
    ap.add_argument("--root", required=True, help="项目根目录（绝对路径）")
    ap.add_argument(
        "--lang",
        default="auto",
        choices=["auto", "ru", "en", "pl", "de", "fr", "es", "it", "sv", "fi", "ja", "ko"],
    )
    ap.add_argument("--top", type=int, default=150, help="每类输出前 N 条（默认 150）")
    ap.add_argument("--min-count", type=int, default=2, help="最低出现次数（默认 2）")
    args = ap.parse_args()

    root = Path(args.root).expanduser().resolve()
    full, chapters = load_texts(root)
    resolved_lang = detect_lang_auto(full) if args.lang == "auto" else args.lang

    print("=" * 62)
    print(" S3 全书专名候选提取")
    print("=" * 62)
    print(f" 项目根 : {root}")
    print(f" 语种   : {resolved_lang}" + (" (auto)" if args.lang == "auto" else ""))
    print(f"[OK] 全文 {len(full):,} 字符；分章 {len(chapters)} 个文件")
    print("[!] 已一次扫全书（shenhai §1.1：不得分阶段提取）")

    buckets = collect(full, resolved_lang)

    def filt(counter: Counter, n: int) -> list[dict]:
        return [
            {"text": t, "count": c}
            for t, c in counter.most_common()
            if c >= args.min_count
        ][:n]

    persons = Counter()
    persons.update(buckets["persons_places_latin"])
    persons.update(buckets["persons_places_cyrillic"])

    confusables = find_confusables(persons)
    abbr_collisions = detect_abbr_collisions(buckets["abbreviations"])

    data = {
        "lang": args.lang,
        "scope": "全书一次扫描",
        "warning": "本文件是候选清单，不是译名表。定名须依 shenhai-cn §4.8 顺序，"
                   "并在 S4 写入《[书名]_词汇表.md》。",
        "stats": {
            "total_chars": len(full),
            "chapter_files": len(chapters),
            "candidate_persons_places": len(persons),
            "candidate_orgs": len(buckets["orgs_upper"]),
            "candidate_abbreviations": len(buckets["abbreviations"]),
        },
        "persons_and_places": filt(persons, args.top),
        "orgs_upper": filt(buckets["orgs_upper"], args.top),
        "abbreviations": filt(buckets["abbreviations"], args.top),
        "ranks_mentioned": filt(buckets["ranks"], args.top),
        "paren_originals": filt(buckets["paren_originals"], args.top),
        "confusable_findings": confusables,
        "abbr_collision_candidates": abbr_collisions,
        "confusable_checklist": CONFUSABLE_HINTS,
    }

    out = root / "work" / "name_candidates.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print("\n" + "=" * 62)
    print(" S3 完成")
    print("=" * 62)
    print(f" 人名/地名候选      {len(persons)}")
    print(f" 机构（全大写）候选  {len(buckets['orgs_upper'])}")
    print(f" 缩写候选           {len(buckets['abbreviations'])}")
    print(f" 军衔词命中         {len(buckets['ranks'])}")
    print(f" 易混项发现         {len(confusables)}")
    print(f" 缩写撞车候选       {len(abbr_collisions)}")
    print(f"\n 产物：{out}")

    if confusables:
        print("\n [易混项前 10 条 —— 必须逐条确认]")
        for c in confusables[:10]:
            print(f"   [{c['type']}] {c['key']}")
            for m in c["members"][:4]:
                print(f"        - {m}")
        if len(confusables) > 10:
            print(f"   … 共 {len(confusables)} 条，详见 JSON")

    print("\n 下一步（S4）：")
    print("   1. 逐条定名，依 §4.8：本书词汇表 → 主词汇表 → 权威工具书 → 通行译法 → 音译入表")
    print("   2. 歧义预警须与词条同处一格，并在词汇表 §七 重复一次")
    print("   3. 概念词（中文无对应）不得造词 → §0.6 停并对接用户")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
