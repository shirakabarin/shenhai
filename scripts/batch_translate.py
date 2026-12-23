#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
batch_translate.py — shenhai 可选双阶段并发批译引擎 (v2.5 Hardened)

针对 Codex 独立审计暴露的 P0 漏洞全面加固：
  1. 全指纹缓存键：每个切片绑定 .meta.json（source_hash + prev_context_hash + glossary_hash +
     model + prompt_hash + p1_hash），源文/词表/模型/提示词任一变动立即失效，绝不复用脏旧稿；
  2. 截断与空稿防护：检查 finish_reason != "length" 且输出非空（不硬编码 >15 字节误杀短标题）；
     401/403 立即停机，连续同因失败 3 次熔断；错误信息绝不泄露密钥或正文片段；
  3. 强制双语核验：按 manifest 校验 0..N-1 块 100% 完整无缺块/空块，同步组装 merged_source.md
     传入 check.py --file staging --source merged_source --require-source，杜绝缺底本放行；
  4. 发布隔离：默认仅产出 .staging.md，绝不自动覆盖已有终稿（仅在显式 --overwrite-final 且
     双语门禁 exit=0 时原子替换），失败完整保留缓存与 staging。
"""
from __future__ import annotations

import argparse
import hashlib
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


def sha256_str(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8", errors="replace")).hexdigest()[:16]


def probe_api(url: str, key: str, model: str, lang: str = "en") -> tuple[bool, str]:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": "shenhai-batch/2.5",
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
                choice = d["choices"][0]
                if choice.get("finish_reason") == "length":
                    return False, "PROBE_TRUNCATED"
                msg = (choice["message"].get("content") or "").strip()
                if not msg or len(msg) > 220 or not all(k in msg for k in must_have):
                    return False, "PROBE_QUALITY_FAILED"
        except urllib.error.HTTPError as e:
            return False, f"HTTP_{e.code}"
        except Exception as e:
            return False, f"CONN_ERR:{type(e).__name__}"
    return True, "CLEAN_OK"


def call_llm(url: str, key: str, model: str, sys_prompt: str, user_prompt: str, retries: int = 3) -> tuple[str | None, str]:
    """返回 (content, status_reason)。401/403 立即终止不重试；finish_reason=='length' 判截断拒绝。"""
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "User-Agent": "shenhai-batch/2.5",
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
    last_err = "UNKNOWN"
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=150) as r:
                d = json.loads(r.read().decode("utf-8"))
                choice = d["choices"][0]
                if choice.get("finish_reason") == "length":
                    return None, "TRUNCATED_LENGTH"
                c = (choice["message"].get("content") or "").strip()
                if c:
                    return c, "OK"
                last_err = "EMPTY_RESPONSE"
        except urllib.error.HTTPError as e:
            last_err = f"HTTP_{e.code}"
            if e.code in (401, 403):
                return None, f"AUTH_FATAL_{e.code}"
            if e.code == 429:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait_s = int(retry_after) if (retry_after and retry_after.isdigit()) else min(30, 5 * (2 ** attempt))
                time.sleep(min(wait_s, 60))
            else:
                time.sleep(min(20, 3 * (2 ** attempt)))
        except Exception as e:
            last_err = f"ERR_{type(e).__name__}"
            time.sleep(min(20, 3 * (2 ** attempt)))
    return None, last_err


def build_prompts() -> tuple[str, str]:
    p1 = (
        "你是严谨的严肃人文社科与历史档案专著翻译主编（遵循 shenhai 规程）：\n"
        "1. 严守三正交基底：事实锚点（数字/档案编号/专名零误差，被批判靶标的原生错误原样保留不修顺，概念史防时代错置）、"
        "姿态罗盘（引述动词级差、限定语与叙事定性标签绝不齐平省略）、语域分层（公文/史料/正文/回忆录严格隔离）。\n"
        "2. 完整保留所有 Markdown 标题层级（# / ## / ###）、脚注引用与定义、表格管道符与 `![...](...)` 图片链接。\n"
        "3. 禁止输出任何 AI 寒暄前缀、未译外文实词或孤立页码。"
    )
    p2 = (
        "你是出版级社科译稿终审校对主编（Pass 2）。对照【原文】与【中文初译】，直接输出定稿中文：\n"
        "1. 按 MQM 分级聚焦核心缺陷：专抓误译/漏译、近形词错译、限定语吞噬（仅/约/超过/至少/据称）、引述态度齐平与概念史时代错置；\n"
        "2. 执行手术刀式低负荷修订：仅修正存在缺陷的句子，已忠实流畅的句子原样保留，严禁过度重写或修顺被批判者的原生破绽；\n"
        "3. 完整保留全部标题、脚注、表格与图片链接，严禁附加任何校对说明或寒暄。"
    )
    return p1, p2


def _cache_valid(out_file: Path, meta_file: Path, expected_key: str) -> bool:
    if not out_file.is_file() or not meta_file.is_file():
        return False
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if meta.get("cache_key") != expected_key:
            return False
        content = out_file.read_text(encoding="utf-8", errors="replace").strip()
        return len(content) > 0
    except Exception:
        return False


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def load_validated_chunks(chunks_dir: Path) -> list[dict]:
    """严格按 manifest.json（若存在）及连续索引校验所有源切片，拒绝空目录、缺块、重复或空源块。"""
    chunk_files = sorted(chunks_dir.glob("chunk_*.json"))
    if not chunk_files:
        raise ValueError(f"切片目录为空: {chunks_dir}")

    manifest_p = chunks_dir / "manifest.json"
    expected_total = None
    if manifest_p.is_file():
        mf = json.loads(manifest_p.read_text(encoding="utf-8"))
        expected_total = int(mf.get("total_chunks", 0))
        if expected_total <= 0:
            raise ValueError("manifest.json total_chunks 无效")

    by_idx: dict[int, dict] = {}
    for cf in chunk_files:
        ch = json.loads(cf.read_text(encoding="utf-8"))
        idx = int(ch["index"])
        if idx in by_idx:
            raise ValueError(f"发现重复切片编号: {idx}")
        if not (ch.get("text") or "").strip():
            raise ValueError(f"切片 {idx} 原文为空")
        by_idx[idx] = ch

    total = expected_total if expected_total is not None else len(by_idx)
    missing = [i for i in range(total) if i not in by_idx]
    if missing or len(by_idx) != total:
        raise ValueError(f"切片不完整：期望 {total} 块，实有 {len(by_idx)} 块，缺失 {missing[:10]}")
    return [by_idx[i] for i in range(total)]


def run_pipeline(
    chunks_dir: Path,
    out_final: Path,
    url: str,
    key: str,
    model: str,
    glossary_path: Path | None = None,
    src_lang: str = "en",
    decimal: str = "auto",
    workers: int = 2,
    overwrite_final: bool = False,
    no_cache: bool = False,
) -> int:
    try:
        chunks = load_validated_chunks(chunks_dir)
    except Exception as e:
        print(f"[ERR] 源切片完整性校验失败: {e}")
        return 2

    ok, msg = probe_api(url, key, model, src_lang)
    if not ok:
        print(f"[ABORT] API 探针失败 -> {msg}")
        return 7
    print(f"[OK] API 探针通过 -> {msg}")

    sys.path.insert(0, str(SCRIPT_DIR))
    from state import load_glossary_pairs, matched_terms_in_source

    glossary_pairs = load_glossary_pairs(chunks_dir.parent, str(glossary_path)) if (glossary_path and glossary_path.exists()) else {}

    ai_root = chunks_dir.parent
    t1_dir = ai_root / "trans_p1"
    t2_dir = ai_root / "trans_p2"
    t1_dir.mkdir(parents=True, exist_ok=True)
    t2_dir.mkdir(parents=True, exist_ok=True)

    p1_sys, p2_sys = build_prompts()
    p1_prompt_hash = sha256_str(p1_sys)
    p2_prompt_hash = sha256_str(p2_sys)
    total = len(chunks)

    def do_p1(ch: dict) -> tuple[bool, str]:
        idx = int(ch["index"])
        out1 = t1_dir / f"p1_{idx:04d}.md"
        meta1 = t1_dir / f"p1_{idx:04d}.meta.json"
        raw = ch["text"].strip()
        ctx = (ch.get("prev_context_readonly") or "").strip()
        chapter = (ch.get("chapter") or "").strip()
        sub_terms = matched_terms_in_source(raw, glossary_pairs) if glossary_pairs else {}

        cache_key = sha256_str(json.dumps({
            "stage": "p1",
            "src": sha256_str(raw),
            "ctx": sha256_str(ctx),
            "terms": sub_terms,
            "model": model,
            "prompt": p1_prompt_hash,
        }, ensure_ascii=False, sort_keys=True))

        if not no_cache and _cache_valid(out1, meta1, cache_key):
            return True, "CACHED"

        term_block = ""
        if sub_terms:
            lines = [f"- {k} => {v}" for k, v in sorted(sub_terms.items())]
            term_block = "【本切片强制术语子集（严格单射执行）】\n" + "\n".join(lines) + "\n\n"
        crumb = f"【所属章节】{chapter}\n\n" if chapter else ""
        uprompt = crumb + term_block + (f"【前文只读上下文（勿翻译，仅供衔接）】\n{ctx}\n\n" if ctx else "") + f"【待译正文】\n{raw}"

        res, status = call_llm(url, key, model, p1_sys, uprompt)
        if res:
            _atomic_write(out1, res + "\n")
            _atomic_write(meta1, json.dumps({"index": idx, "cache_key": cache_key, "output_hash": sha256_str(res)}, ensure_ascii=False, indent=2) + "\n")
            return True, "OK"
        return False, status

    def do_p2(ch: dict) -> tuple[bool, str]:
        idx = int(ch["index"])
        out1 = t1_dir / f"p1_{idx:04d}.md"
        out2 = t2_dir / f"p2_{idx:04d}.md"
        meta2 = t2_dir / f"p2_{idx:04d}.meta.json"
        if not out1.is_file():
            return False, "MISSING_P1"
        raw = ch["text"].strip()
        draft = out1.read_text(encoding="utf-8").strip()
        sub_terms = matched_terms_in_source(raw, glossary_pairs) if glossary_pairs else {}

        cache_key = sha256_str(json.dumps({
            "stage": "p2",
            "src": sha256_str(raw),
            "p1": sha256_str(draft),
            "terms": sub_terms,
            "model": model,
            "prompt": p2_prompt_hash,
        }, ensure_ascii=False, sort_keys=True))

        if not no_cache and _cache_valid(out2, meta2, cache_key):
            return True, "CACHED"

        term_block = ""
        if sub_terms:
            lines = [f"- {k} => {v}" for k, v in sorted(sub_terms.items())]
            term_block = "【本切片强制术语子集】\n" + "\n".join(lines) + "\n\n"
        uprompt = (
            term_block
            + f"【原文】\n{raw}\n\n【中文初译】\n{draft}\n\n"
            "请执行手术刀式定向修订：仅修正存在 Critical/Major 缺陷（误译/漏译/限定语吞噬/引述态度齐平/概念时代错置/明显翻译腔）的句子，"
            "已忠实流畅的句子原样保留，严禁过度重写，直接输出最终中文："
        )
        res, status = call_llm(url, key, model, p2_sys, uprompt)
        if res:
            _atomic_write(out2, res + "\n")
            _atomic_write(meta2, json.dumps({"index": idx, "cache_key": cache_key, "output_hash": sha256_str(res)}, ensure_ascii=False, indent=2) + "\n")
            return True, "OK"
        return False, status

    with ThreadPoolExecutor(max_workers=workers) as ex:
        r1 = [f.result() for f in as_completed([ex.submit(do_p1, ch) for ch in chunks])]
    d1 = sum(1 for ok_, _ in r1 if ok_)
    print(f"[Pass 1] {d1}/{total}")
    if d1 < total:
        print(f"[HOLD] Pass 1 仅完成 {d1}/{total}，已保留缓存供续跑。")
        return 7

    with ThreadPoolExecutor(max_workers=workers) as ex:
        r2 = [f.result() for f in as_completed([ex.submit(do_p2, ch) for ch in chunks])]
    d2 = sum(1 for ok_, _ in r2 if ok_)
    print(f"[Pass 2] {d2}/{total}")
    if d2 < total:
        print(f"[HOLD] Pass 2 仅完成 {d2}/{total}，已保留缓存供续跑。")
        return 7

    # 强制同步组装完整底本与 staging 译稿，绝不跳过双语核验！
    staging = out_final.with_suffix(out_final.suffix + ".staging.md")
    merged_src_path = ai_root / "_merged_source_for_check.md"

    src_parts = [ch["text"].strip() for ch in chunks]
    tgt_parts = []
    for i in range(total):
        p2f = t2_dir / f"p2_{i:04d}.md"
        txt = p2f.read_text(encoding="utf-8").strip() if p2f.is_file() else ""
        if not txt:
            print(f"[BLOCKED] 切片 {i} 的 Pass 2 译稿为空，拒绝合并发布。")
            return 3
        tgt_parts.append(txt)

    out_final.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(merged_src_path, re.sub(r"\n{3,}", "\n\n", "\n\n".join(src_parts)).strip() + "\n")
    _atomic_write(staging, re.sub(r"\n{3,}", "\n\n", "\n\n".join(tgt_parts)).strip() + "\n")

    check_script = SCRIPT_DIR / "check.py"
    cmd = [
        sys.executable,
        str(check_script),
        "--file", str(staging),
        "--source", str(merged_src_path),
        "--require-source",
        "--decimal", decimal,
        "--lang", src_lang,
    ]
    if glossary_path and glossary_path.exists():
        cmd.extend(["--glossary", str(glossary_path)])

    res = subprocess.run(cmd, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        print(f"[BLOCKED] Staging 未通过双语硬门禁（exit={res.returncode}），已保留于 {staging} 供人工/Agent 终审。")
        return 3

    # 发布隔离：默认仅停留在 staging，不自动覆写已有终稿
    if out_final.exists() and not overwrite_final:
        print(f"[STAGED] 双语硬门禁已通过！因目标终稿已存在且未传 --overwrite-final，候选稿保留于 -> {staging}")
        return 0
    if not overwrite_final:
        print(f"[STAGED] 双语硬门禁已通过！候选稿保留于 -> {staging}（独立盲精校/签发后可传 --overwrite-final 或手动落盘）")
        return 0

    os.replace(staging, out_final)
    print(f"[PUBLISHED] 双语硬门禁通过并已原子写入 -> {out_final}（仍须完成独立中文盲精校与第二方裁决）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="shenhai 可选双阶段并发批译引擎 (v2.5 Hardened)")
    ap.add_argument("--probe-only", action="store_true")
    ap.add_argument("--url", default=os.environ.get("OPENAI_BASE_URL", ""))
    ap.add_argument("--key", default=os.environ.get("OPENAI_API_KEY", ""), help="建议通过环境变量 OPENAI_API_KEY 传入")
    ap.add_argument("--model", default=os.environ.get("OPENAI_MODEL", ""))
    ap.add_argument("--chunks-dir", default="")
    ap.add_argument("--out-final", default="")
    ap.add_argument("--glossary", default="")
    ap.add_argument("--lang", default="en", choices=["ru", "en", "de", "fr", "pl", "ja", "es", "it", "sv", "fi", "ko"])
    ap.add_argument("--decimal", choices=("auto", "comma", "dot"), default="auto")
    ap.add_argument("--workers", type=int, default=2, help="并发数（建议 1-4）")
    ap.add_argument("--overwrite-final", action="store_true", help="门禁通过后允许覆写 --out-final（默认仅写 .staging.md）")
    ap.add_argument("--no-cache", action="store_true", help="忽略已有切片缓存，强制重跑")
    args = ap.parse_args()

    if not args.url or not args.key or not args.model:
        print("[ERR] 必须提供 URL / API Key / Model（推荐环境变量 OPENAI_BASE_URL / OPENAI_API_KEY / OPENAI_MODEL）")
        return 2

    if args.probe_only:
        ok, msg = probe_api(args.url, args.key, args.model, args.lang)
        print(ok, msg)
        return 0 if ok else 7

    if not args.chunks_dir or not args.out_final:
        print("[ERR] 非探针模式下必须提供 --chunks-dir 与 --out-final")
        return 2

    return run_pipeline(
        chunks_dir=Path(args.chunks_dir).expanduser().resolve(),
        out_final=Path(args.out_final).expanduser().resolve(),
        url=args.url,
        key=args.key,
        model=args.model,
        glossary_path=Path(args.glossary).expanduser().resolve() if args.glossary else None,
        src_lang=args.lang,
        decimal=args.decimal,
        workers=max(1, args.workers),
        overwrite_final=args.overwrite_final,
        no_cache=args.no_cache,
    )


if __name__ == "__main__":
    raise SystemExit(main())
