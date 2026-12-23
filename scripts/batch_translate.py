#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
batch_translate.py — shenhai 可选双阶段并发批译引擎（四道物理硬锁版）

适用场景：大部头专著/档案的批量初译与对照精校（OpenAI-Compatible API）。
四道硬锁：
  1. 开跑前 probe_api 探针防脏通道/人设注入/401/429 熔断；
  2. 语义切片输入（来自 prep.py），每块附带 prev_context_readonly 只读上文；
  3. 强制 Pass 1（初译 + 术语表预注入）→ Pass 2（对照原文精校去 AI 腔与近形词纠错），支持断点续传；
  4. 合并到 .staging.md 后强制调用 check.py 门禁，未通过绝不覆写终稿、保留缓存交由 Pass 3 人工/Agent 终审。

凭证读取顺序：CLI 参数 > 环境变量 OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent

PROBES_BY_LANG = {
    "ru": [
        ("В 1945 году были опубликованы лишь около 30 тысяч документов.", ["1945", "30"]),
        ("Комиссия утверждала, что реформа завершена.", ["委员会", "改革"]),
    ],
    "en": [
        ("Only about 30,000 records survived the 1945 fire.", ["30", "1945"]),
        ("The committee claimed that the reform was complete.", ["委员会", "改革"]),
    ],
    "de": [
        ("Nach den Akten sank der Index um -12,5% auf 1.234,56 Punkte.", ["12.5", "1234.56"]),
        ("Die Kommission behauptete, die Reform sei abgeschlossen.", ["委员会", "改革"]),
    ],
}


def probe_api(url: str, key: str, model: str, lang: str = "en") -> tuple[bool, str]:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": "shenhai-batch/2.3",
    }
    probes = PROBES_BY_LANG.get(lang, PROBES_BY_LANG["en"])
    for src, must_have in probes:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": "你是严肃学术翻译专家。只输出纯中文译文，禁止任何前缀、寒暄或角色扮演。"},
                {"role": "user", "content": f"直接翻译为中文：{src}"},
            ],
            "temperature": 0.1,
            "max_tokens": 200,
        }
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=25) as r:
                d = json.loads(r.read().decode("utf-8"))
                msg = (d["choices"][0]["message"].get("content") or "").strip()
                if not msg or len(msg) > 200 or not all(k in msg for k in must_have):
                    return False, f"POISONED_OR_DIRTY_RESPONSE: {msg[:100]}"
        except urllib.error.HTTPError as e:
            return False, f"HTTP_{e.code}: {e.read().decode('utf-8', errors='ignore')[:120]}"
        except Exception as e:
            return False, f"CONN_ERR: {e}"
    return True, "CLEAN_OK"


def call_llm(url: str, key: str, model: str, sys_prompt: str, user_prompt: str, retries: int = 4) -> str | None:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": "shenhai-batch/2.3",
    }
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 8192,
    }
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=150) as r:
                d = json.loads(r.read().decode("utf-8"))
                c = (d["choices"][0]["message"].get("content") or "").strip()
                if len(c) > 5:
                    return c
        except Exception:
            time.sleep(min(25, 3 * (2 ** attempt)))
    return None


def build_prompts(glossary_txt: str) -> tuple[str, str]:
    p1 = (
        "你是严谨的严肃人文社科与历史档案专著翻译主编（遵循 shenhai 规程）：\n"
        "1. 严守三正交基底：事实锚点（数字/档案编号/专名零误差，被批判靶标的原生错误原样保留不修顺）、姿态罗盘（引述动词级差与限定语绝不齐平省略）、语域分层（公文/史料/正文/回忆录严格隔离）。\n"
        "2. 完整保留所有 Markdown 标题层级（# / ## / ###）、脚注引用与定义、表格管道符与 `![...](...)` 图片链接。\n"
        "3. 禁止输出任何 AI 寒暄前缀、未译外文实词或孤立页码。\n"
    )
    p2 = (
        "你是出版级社科译稿终审校对主编（Pass 2）。对照【原文】与【中文初译】，直接输出定稿中文：\n"
        "1. 按 MQM 错误分类聚焦核心缺陷：专抓误译/漏译、近形词错译、限定语吞噬（仅/约/超过/至少/据称）、引述态度齐平与概念史术语错位；\n"
        "2. 消除翻译腔与长定语套娃（压缩“进行了XX”、拆解欧化从句），做到“译者消失”，严禁过度润色或修顺被批判者的原生破绽；\n"
        "3. 完整保留全部标题、脚注、表格与图片链接，严禁附加任何校对说明或寒暄。"
    )
    if glossary_txt:
        p1 += f"4. 本书强制术语表：\n{glossary_txt}\n"
    return p1, p2


def run_pipeline(
    chunks_dir: Path,
    out_final: Path,
    url: str,
    key: str,
    model: str,
    glossary_path: Path | None = None,
    src_lang: str = "en",
    workers: int = 6,
) -> int:
    ok, msg = probe_api(url, key, model, src_lang)
    if not ok:
        print(f"[ABORT] API 探针失败 -> {msg}")
        return 2
    print(f"[OK] API 探针通过 -> {msg}")

    # 动态切片术语子集注入（避免全书几百条术语灌入稀释注意力）
    sys.path.insert(0, str(SCRIPT_DIR))
    from state import load_glossary_pairs, matched_terms_in_source

    glossary_pairs = load_glossary_pairs(chunks_dir.parent, str(glossary_path)) if (glossary_path and glossary_path.exists()) else {}

    ai_root = chunks_dir.parent
    t1_dir = ai_root / "trans_p1"
    t2_dir = ai_root / "trans_p2"
    t1_dir.mkdir(parents=True, exist_ok=True)
    t2_dir.mkdir(parents=True, exist_ok=True)

    p1_base, p2_sys = build_prompts("")
    chunk_files = sorted(chunks_dir.glob("chunk_*.json"))
    total = len(chunk_files)
    if total == 0:
        print(f"[ERR] 未找到 chunk_*.json: {chunks_dir}")
        return 1

    def do_p1(cf: Path) -> bool:
        ch = json.loads(cf.read_text(encoding="utf-8"))
        idx = int(ch["index"])
        out1 = t1_dir / f"p1_{idx:04d}.md"
        if out1.exists() and out1.stat().st_size > 15:
            return True
        ctx = ch.get("prev_context_readonly", "")
        raw = ch["text"].strip()
        chapter = ch.get("chapter", "")
        sub_terms = matched_terms_in_source(raw, glossary_pairs) if glossary_pairs else {}
        term_block = ""
        if sub_terms:
            lines = [f"- {k} => {v}" for k, v in list(sub_terms.items())[:80]]
            term_block = "【本切片强制术语子集（严格单射执行）】\n" + "\n".join(lines) + "\n\n"
        crumb = f"【所属章节】{chapter}\n\n" if chapter else ""
        uprompt = crumb + term_block + (f"【前文只读上下文（勿翻译，仅供衔接）】\n{ctx}\n\n" if ctx else "") + f"【待译正文】\n{raw}"
        res = call_llm(url, key, model, p1_base, uprompt)
        if res:
            out1.write_text(res, encoding="utf-8")
            return True
        return False

    def do_p2(cf: Path) -> bool:
        ch = json.loads(cf.read_text(encoding="utf-8"))
        idx = int(ch["index"])
        out1 = t1_dir / f"p1_{idx:04d}.md"
        out2 = t2_dir / f"p2_{idx:04d}.md"
        if out2.exists() and out2.stat().st_size > 15:
            return True
        if not out1.exists():
            return False
        raw = ch["text"].strip()
        draft = out1.read_text(encoding="utf-8").strip()
        uprompt = (
            f"【原文】\n{raw}\n\n【中文初译】\n{draft}\n\n"
            "请执行手术刀式定向修订：仅修正存在 Critical/Major 缺陷（误译/漏译/限定语吞噬/引述态度齐平/概念时代错置/明显翻译腔）的句子，"
            "已忠实流畅的句子原样保留，严禁过度重写，直接输出最终中文："
        )
        res = call_llm(url, key, model, p2_sys, uprompt)
        if res:
            out2.write_text(res, encoding="utf-8")
            return True
        return False

    with ThreadPoolExecutor(max_workers=workers) as ex:
        d1 = sum(1 for f in as_completed([ex.submit(do_p1, cf) for cf in chunk_files]) if f.result())
    print(f"[Pass 1] {d1}/{total}")

    with ThreadPoolExecutor(max_workers=workers) as ex:
        d2 = sum(1 for f in as_completed([ex.submit(do_p2, cf) for cf in chunk_files]) if f.result())
    print(f"[Pass 2] {d2}/{total}")

    if d2 < total:
        print(f"[HOLD] Pass 2 仅完成 {d2}/{total}，拒绝覆写终稿，缓存已保留支持续跑。")
        return 3

    staging = out_final.with_suffix(out_final.suffix + ".staging.md")
    parts = [(t2_dir / f"p2_{i:04d}.md").read_text(encoding="utf-8").strip() for i in range(total)]
    merged = re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip() + "\n"
    out_final.parent.mkdir(parents=True, exist_ok=True)
    staging.write_text(merged, encoding="utf-8")

    check_script = SCRIPT_DIR / "check.py"
    cmd = [sys.executable, str(check_script), "--file", str(staging), "--lang", src_lang]
    if glossary_path and glossary_path.exists():
        cmd.extend(["--glossary", str(glossary_path)])

    res = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(f"[BLOCKED] Staging 未通过统一硬门禁（exit={res.returncode}），已保留于 {staging} 供人工/Agent Pass 3 终审。")
        return 1

    os.replace(staging, out_final)
    print(f"[READY FOR PASS 3 SIGN-OFF] 已通过硬门禁并原子落盘 -> {out_final}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 可选双阶段并发批译引擎（不锁模型与厂商）")
    ap.add_argument("--probe-only", action="store_true", help="仅测试 API 通道是否干净可用")
    ap.add_argument("--url", default=os.environ.get("OPENAI_BASE_URL", ""), help="Chat Completions URL（或设 OPENAI_BASE_URL）")
    ap.add_argument("--key", default=os.environ.get("OPENAI_API_KEY", ""), help="API Key（或设 OPENAI_API_KEY）")
    ap.add_argument("--model", default=os.environ.get("OPENAI_MODEL", ""), help="模型名（或设 OPENAI_MODEL）")
    ap.add_argument("--chunks-dir", default="", help="prep.py 生成的 chunks 目录")
    ap.add_argument("--out-final", default="", help="终稿输出 .md 路径")
    ap.add_argument("--glossary", default="", help="词汇表 .md 路径（可选）")
    ap.add_argument("--lang", default="en", choices=["ru", "en", "de", "fr", "pl", "ja", "es", "it", "sv", "fi", "ko"])
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    if not args.url or not args.key or not args.model:
        print("[ERR] 必须提供 --url / --key / --model（或设置 OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL）")
        return 1

    if args.probe_only:
        ok, msg = probe_api(args.url, args.key, args.model, args.lang)
        print(ok, msg)
        return 0 if ok else 2

    if not args.chunks_dir or not args.out_final:
        print("[ERR] 非探针模式下必须提供 --chunks-dir 与 --out-final")
        return 1

    return run_pipeline(
        chunks_dir=Path(args.chunks_dir).expanduser().resolve(),
        out_final=Path(args.out_final).expanduser().resolve(),
        url=args.url,
        key=args.key,
        model=args.model,
        glossary_path=Path(args.glossary).expanduser().resolve() if args.glossary else None,
        src_lang=args.lang,
        workers=args.workers,
    )


if __name__ == "__main__":
    raise SystemExit(main())
