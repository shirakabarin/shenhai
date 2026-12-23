#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_shenhai.py — shenhai v2.5 严肃社科全链路自动化回归测试（纯标准库 unittest）

覆盖 Codex 独立审计与本地升级的全部关键边界（每项负例均做退出码 + 精确 rule_id 断言）：
  1. env_check.py 开源跨平台体检（零 FutureWarning / apt 噪音）
  2. check.py 德文档案正例（含合法译者注 [^译1] 复述页码 14 + Kapitel 3→第三章，须退出 0）
     + 独立单缺陷负例：反序括号 `）（`、空译稿、缺强制底本、术语漂移、数字缺失、正常“这是史料。”不误报
  3. check.py 单文件俄译中门禁（AI 寒暄、西里尔残词、英文渗漏、相邻重复行、孤立页码）
  4. clean.py 保护正文年份 1945、显式 --strip-page-markers 剥离 `- 42 -`、错列表格仅只读诊断绝不拼格
  5. prep.py 原生 EPUB 解析 + FB2 独立 notes 注释体保留 + 防覆盖非空切片目录（exit=5）+ --request JSON
  6. state.py Hash 增量状态机（plan / record / glossary_term_mismatch / context 动态子集）
  7. names.py (--lang auto) 全书专名与易混项扫描
  8. build_typst.py (book & paper + --request JSON) 实编真实 PDF 并用 pypdf 回读文本验证：
     正文 `> 注意：原话` 与 `1945` 保留、`<!-- P001 -->` 剥离、无“第X页”页眉、无擅补默认署名
  9. batch_translate.py 离线 mock 实跑：
     (a) 模型漏译数字时被强制双语核验拦截（exit=3），绝不覆盖 out_final；
     (b) 源文变更且 API 失败时因 cache_key 失效拒绝复用旧缓存（exit=7）；
     (c) 双语通过时默认仅停留在 .staging.md，不覆写已有 out_final。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_ROOT / "scripts"
TMP_BASE = SKILL_ROOT.parent / "_tmp_shenhai_tests"


def run_py(script_name: str, args: list[str]) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-B", str(SCRIPTS / script_name)] + args
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def create_minimal_epub(path: Path) -> None:
    with zipfile.ZipFile(str(path), "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
            '<body><h1>Chapter 1: Archival Evidence</h1>'
            '<p>Only about 30,000 records survived in the National Archive. Leon Trotsky addressed the committee.</p>'
            '<blockquote>The commission claimed that all documents were preserved.</blockquote></body></html>',
        )


def create_minimal_fb2_with_notes(path: Path) -> None:
    xml = """<?xml version="1.0" encoding="utf-8"?>
<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0">
  <body>
    <section>
      <title><p>Глава 1</p></title>
      <epigraph><p>Архивный эпиграф</p></epigraph>
      <p>Основной текст документа 1945 года.</p>
    </section>
  </body>
  <body name="notes">
    <section id="n1">
      <title><p>1</p></title>
      <p>РГАСПИ, ф. 17, оп. 3, д. 102.</p>
    </section>
  </body>
</FictionBook>
"""
    path.write_text(xml, encoding="utf-8")


class TestShenhaiSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if TMP_BASE.exists():
            shutil.rmtree(TMP_BASE)
        TMP_BASE.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        if TMP_BASE.exists():
            shutil.rmtree(TMP_BASE, ignore_errors=True)

    def test_01_env_check(self):
        r = run_py("env_check.py", [])
        self.assertEqual(r.returncode, 0, msg=r.stdout + "\n" + r.stderr)
        self.assertNotIn("FutureWarning", r.stderr)
        self.assertNotIn("apt install", r.stdout)

    def test_02_check_social_and_hardened_negative_rules(self):
        d = TMP_BASE / "de_archive"
        d.mkdir(parents=True, exist_ok=True)
        gloss = d / "glossary.md"
        gloss.write_text(
            "| 原文 | 中文译名 | 备注 |\n|---|---|---|\n"
            "| Reichswirtschaftsministerium | 帝国经济部 | 机构 |\n"
            "| Reparationskommission | 赔款委员会 | 机构 |\n",
            encoding="utf-8",
        )
        src = d / "src.md"
        src.write_text(
            "# Kapitel 3: Währungsreform\n\n"
            "Nach den Akten des Reichswirtschaftsministerium (BA-MA, RW 19/142) sank der Index um -12,5% "
            "auf 1.234,56 Punkte, während die Reparationskommission lediglich etwa 0,4% behauptete.[^1]\n\n"
            "[^1]: BA-MA, RW 19/142, Bl. 14.\n",
            encoding="utf-8",
        )
        # 含合法译者注（含额外编号 1 与页码 14）+ Kapitel 3 -> 第三章 + 正常正文“这是史料。”
        good = d / "good.md"
        good.write_text(
            "# 第三章　货币改革\n\n"
            "这是史料。据帝国经济部档案（BA-MA, RW 19/142），该指数下降 -12.5% 至 1234.56 点，"
            "而赔款委员会声称仅有约 0.4%。[^1][^译1]\n\n"
            "[^1]: BA-MA, RW 19/142, Bl. 14.\n"
            "[^译1]: 档案原件页码记为 Bl. 14，另参见译注编号说明 99。\n",
            encoding="utf-8",
        )
        rep_good = d / "good.json"
        rg = run_py("check.py", ["--file", str(good), "--source", str(src), "--require-source", "--glossary", str(gloss), "--decimal", "comma", "--lang", "de", "--json", str(rep_good)])
        self.assertEqual(rg.returncode, 0, msg=rg.stdout)

        # 单缺陷 1：反序括号 `）（` 必须触发 BRACKET_STACK_ERROR
        rev_b = d / "rev_bracket.md"
        rev_b.write_text("测试反序括号 ）（ 文本。\n", encoding="utf-8")
        j_rev = d / "rev.json"
        r_rev = run_py("check.py", ["--file", str(rev_b), "--json", str(j_rev)])
        self.assertEqual(r_rev.returncode, 3)
        self.assertIn("BRACKET_STACK_ERROR", json.loads(j_rev.read_text(encoding="utf-8"))[0]["fired_rule_ids"])

        # 单缺陷 2：空译稿必须触发 EMPTY_TARGET
        empty_f = d / "empty.md"
        empty_f.write_text("   \n\n", encoding="utf-8")
        j_emp = d / "emp.json"
        r_emp = run_py("check.py", ["--file", str(empty_f), "--json", str(j_emp)])
        self.assertEqual(r_emp.returncode, 3)
        self.assertIn("EMPTY_TARGET", json.loads(j_emp.read_text(encoding="utf-8"))[0]["fired_rule_ids"])

        # 单缺陷 3：强制双语模式下缺底本必须触发 MISSING_REQUIRED_SOURCE
        j_nosrc = d / "nosrc.json"
        r_nosrc = run_py("check.py", ["--file", str(good), "--require-source", "--json", str(j_nosrc)])
        self.assertEqual(r_nosrc.returncode, 3)
        self.assertIn("MISSING_REQUIRED_SOURCE", json.loads(j_nosrc.read_text(encoding="utf-8"))[0]["fired_rule_ids"])

        # 单缺陷 4：术语漂移 + 漏数字
        bad_term = d / "bad_term.md"
        bad_term.write_text(
            "# 第三章　货币改革\n\n"
            "据德国经济部档案（BA-MA, RW 19/142），该指数降至 1234.56 点，赔款委员会声称仅有约 0.4%。[^1]\n\n"
            "[^1]: BA-MA, RW 19/142, Bl. 14.\n",
            encoding="utf-8",
        )
        j_bad = d / "bad.json"
        r_bad = run_py("check.py", ["--file", str(bad_term), "--source", str(src), "--glossary", str(gloss), "--decimal", "comma", "--json", str(j_bad)])
        self.assertEqual(r_bad.returncode, 3)
        fired = json.loads(j_bad.read_text(encoding="utf-8"))[0]["fired_rule_ids"]
        self.assertIn("GLOSSARY_DRIFT", fired)
        self.assertIn("NUMBER_DIFF", fired)

    def test_03_russian_delivery_gate(self):
        d = TMP_BASE / "ru_gate"
        d.mkdir(parents=True, exist_ok=True)
        good = d / "good.md"
        good.write_text("# 第一章　红军建制\n\n全俄中央执行委员会〔ВЦИК〕于 1918 年发布命令。\n", encoding="utf-8")
        bad = d / "bad.md"
        bad.write_text(
            "以下是为您翻译的正文：\n\n24\n\n"
            "该委员会 предусматривалось 要求部队 rigidly 执行命令。\n\n"
            "这是一段超过二十五个字并且紧邻重复出现两次的异常测试长句子用于触发重复行检测。\n"
            "这是一段超过二十五个字并且紧邻重复出现两次的异常测试长句子用于触发重复行检测。\n",
            encoding="utf-8",
        )
        self.assertEqual(run_py("check.py", ["--file", str(good), "--lang", "ru"]).returncode, 0)
        j_ru = d / "ru.json"
        rb = run_py("check.py", ["--file", str(bad), "--lang", "ru", "--json", str(j_ru)])
        self.assertEqual(rb.returncode, 3)
        fired = json.loads(j_ru.read_text(encoding="utf-8"))[0]["fired_rule_ids"]
        for expected_rule in ("AI_PREAMBLE", "ORPHAN_PAGE_NUM", "CYRILLIC_LEAK", "EN_LEAK_IN_RU", "DUPLICATE_ADJ_LINE"):
            self.assertIn(expected_rule, fired)

    def test_04_clean_lossless_and_no_year_deletion(self):
        d = TMP_BASE / "clean_test"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "dirty.md"
        f.write_text(
            "档案\n\n1945\n\n- 42 -\n\n参见\U000f0814档案汇编\U000f0815。\n\n"
            "| 甲 | 乙 | 丙 |\n|---|---|---|\n| 1 | 2 |\n",
            encoding="utf-8",
        )
        out = d / "cleaned.md"
        r = run_py("clean.py", [str(f), "--out", str(out), "--strip-page-markers"])
        self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
        rep = json.loads(r.stdout)
        txt = out.read_text(encoding="utf-8")
        # 必须保留 1945 年份！仅剥离带明确分页外框的 `- 42 -`；错列表格只报告不篡改！
        self.assertIn("\n1945\n", txt)
        self.assertNotIn("- 42 -", txt)
        self.assertIn("《档案汇编》", txt)
        self.assertIn("| 1 | 2 |", txt)
        self.assertEqual(len(rep["table_mismatches"]), 1)

    def test_05_prep_epub_fb2_notes_and_no_clobber(self):
        d = TMP_BASE / "prep_formats"
        d.mkdir(parents=True, exist_ok=True)

        # EPUB + --request JSON + 防覆盖
        epub = d / "sample's (1946).epub"
        create_minimal_epub(epub)
        out_md = d / "work" / "_底本_semantic.md"
        cdir = d / "work" / "chunks"
        req = d / "request.json"
        req.write_text(json.dumps({"source": str(epub), "out_md": str(out_md), "chunks_dir": str(cdir), "max_chars": 150}, ensure_ascii=False), encoding="utf-8")
        r1 = run_py("prep.py", ["--request", str(req)])
        self.assertEqual(r1.returncode, 0, msg=r1.stdout + r1.stderr)
        self.assertIn("# Chapter 1: Archival Evidence", out_md.read_text(encoding="utf-8"))

        # 非空 chunks_dir 不传 --force 必须拒绝覆盖 (exit=5)
        r_clobber = run_py("prep.py", ["--request", str(req)])
        self.assertEqual(r_clobber.returncode, 5)

        # FB2 独立 notes body 必须完整保留为脚注
        fb2 = d / "doc.fb2"
        create_minimal_fb2_with_notes(fb2)
        fb2_md = d / "fb2_out.md"
        r2 = run_py("prep.py", ["--source", str(fb2), "--out-md", str(fb2_md)])
        self.assertEqual(r2.returncode, 0, msg=r2.stdout + r2.stderr)
        fb2_txt = fb2_md.read_text(encoding="utf-8")
        self.assertIn("> Архивный эпиграф", fb2_txt)
        self.assertIn("[^n1]: РГАСПИ, ф. 17, оп. 3, д. 102.", fb2_txt)

    def test_06_state_incremental_and_context(self):
        d = TMP_BASE / "state_test"
        work = d / "work"
        cdir = work / "chunks"
        odir = work / "trans_p2"
        odir.mkdir(parents=True, exist_ok=True)
        src = d / "src.md"
        src.write_text(
            "# Chapter 1\n\nThe Reparations Commission published the 1946 report.\n\n"
            "# Chapter 2\n\nThe Ministry of Economy reviewed regional trade balances.\n",
            encoding="utf-8",
        )
        run_py("prep.py", ["--source", str(src), "--out-md", str(work / "_底本_semantic.md"), "--chunks-dir", str(cdir), "--max-chars", "120"])
        gloss = d / "本书_词汇表.md"
        gloss.write_text("| 原文 | 中文译名 | 备注 |\n|---|---|---|\n| Reparations Commission | 赔款委员会 | 机构 |\n| Ministry of Economy | 经济部 | 机构 |\n", encoding="utf-8")
        (odir / "p2_0000.md").write_text("# 第一章\n\n赔款委员会发布了 1946 年报告。\n", encoding="utf-8")
        (odir / "p2_0001.md").write_text("# 第二章\n\n经济部审查了地区贸易差额。\n", encoding="utf-8")

        self.assertEqual(run_py("state.py", ["record", "--root", str(d), "--all"]).returncode, 0)
        gloss.write_text("| 原文 | 中文译名 | 备注 |\n|---|---|---|\n| Reparations Commission | 赔偿委员会 | 修订 |\n| Ministry of Economy | 经济部 | 机构 |\n", encoding="utf-8")
        plan = json.loads(run_py("state.py", ["plan", "--root", str(d), "--json"]).stdout)
        self.assertEqual(plan["summary"]["update"], 1)
        self.assertEqual(plan["summary"]["up_to_date"], 1)

        ctx = json.loads(run_py("state.py", ["context", "--root", str(d), "--chunk", "1"]).stdout)
        self.assertEqual(ctx["glossary_matched"], 1)
        self.assertIn("Ministry of Economy", ctx["chunk_glossary_subset"])

    def test_07_names_auto(self):
        d = TMP_BASE / "names_auto"
        work = d / "work"
        work.mkdir(parents=True, exist_ok=True)
        src = d / "book.md"
        src.write_text("# Chapter 1\n\nLeon Trotsky and Mikhail Tukhachevskii met in Moscow. Mikhail Tukhachevskii wrote to Petrograd.\n", encoding="utf-8")
        run_py("prep.py", ["--source", str(src), "--out-md", str(work / "_底本_semantic.md")])
        self.assertEqual(run_py("names.py", ["--root", str(d), "--lang", "auto"]).returncode, 0)
        self.assertTrue((work / "name_candidates.json").is_file())

    def test_08_build_typst_and_pdf_readback(self):
        d = TMP_BASE / "typst_build"
        out_dir = d / "out"
        d.mkdir(parents=True, exist_ok=True)
        md = d / "sample.md"
        md.write_text(
            "<!-- P001 -->\n\n"
            "# 第一章　档案考据与统计\n\n"
            "1945\n\n"
            "> 注意：这是档案中的原话，绝不可被施工清洗误删。\n\n"
            "据档案记录（BA-MA, RW 19/142），指数变动为 -12.5%，仅约 3 万份材料留存。[^1]\n\n"
            "| 指标 | 1945 年 | 1946 年 |\n|---|---|---|\n| 产量指数 | 100.0 | 87.5 |\n\n"
            "[^1]: 联邦军事档案馆，RW 19/142，第 14 页。\n",
            encoding="utf-8",
        )
        import pypdf
        for style, trim in (("book", "16k"), ("paper", "a4")):
            req = d / f"req_{style}.json"
            req.write_text(json.dumps({"md": str(md), "out_dir": str(out_dir), "style": style, "trim": trim, "book_title": f"测试样本_{style}"}, ensure_ascii=False), encoding="utf-8")
            r = run_py("build_typst.py", ["--request", str(req)])
            self.assertEqual(r.returncode, 0, msg=f"style={style}\n{r.stdout}\n{r.stderr}")
            pdf = out_dir / f"测试样本_{style}_中译版.pdf"
            reader = pypdf.PdfReader(str(pdf))
            full_txt = "\n".join(page.extract_text() or "" for page in reader.pages)
            self.assertIn("注意：这是档案中的原话", full_txt)
            self.assertIn("1945", full_txt)
            self.assertNotIn("P001", full_txt)
            self.assertNotIn("佚名", full_txt)
            self.assertNotIn("第 1 页", full_txt)
            self.assertNotIn("第 3 页", full_txt)

    def test_09_batch_translate_hardening_offline(self):
        sys.path.insert(0, str(SCRIPTS))
        import batch_translate

        d = TMP_BASE / "batch_hardened"
        cdir = d / "work" / "chunks"
        cdir.mkdir(parents=True, exist_ok=True)
        out_final = d / "final.md"
        out_final.write_text("EXISTING_SIGNED_FINAL\n", encoding="utf-8")

        # 场景 A：源文含 123，但模型漏译数字 -> 必须被强制双语门禁拦截 (exit=3)，绝不覆写 out_final
        (cdir / "chunk_0000.json").write_text(json.dumps({"index": 0, "chapter": "Ch1", "text": "Archive record 123 survived."}, ensure_ascii=False), encoding="utf-8")
        (cdir / "manifest.json").write_text(json.dumps({"total_chunks": 1}), encoding="utf-8")

        with mock.patch.object(batch_translate, "probe_api", return_value=(True, "OK")), \
             mock.patch.object(batch_translate, "call_llm", return_value=("档案记录得以留存。", "OK")):
            rc_drop = batch_translate.run_pipeline(cdir, out_final, "http://mock", "k", "m", src_lang="en")
        self.assertEqual(rc_drop, 3)
        self.assertEqual(out_final.read_text(encoding="utf-8"), "EXISTING_SIGNED_FINAL\n")

        # 场景 B：换模型 m2（或 --no-cache）返回含 123 的合法译文 -> 缓存按模型名自动失效并重跑，双语通过但默认仅写 .staging.md
        with mock.patch.object(batch_translate, "probe_api", return_value=(True, "OK")), \
             mock.patch.object(batch_translate, "call_llm", return_value=("档案记录 123 得以留存。", "OK")):
            rc_ok = batch_translate.run_pipeline(cdir, out_final, "http://mock", "k", "m2", src_lang="en")
        self.assertEqual(rc_ok, 0)
        self.assertEqual(out_final.read_text(encoding="utf-8"), "EXISTING_SIGNED_FINAL\n")
        self.assertTrue(out_final.with_suffix(".md.staging.md").is_file())

        # 场景 C：保持同模型 m2，但将源文改为 456 且令 call_llm 失败 -> 因 cache_key 含 source_hash，必须拒绝复用旧 123 缓存 (exit=7)
        (cdir / "chunk_0000.json").write_text(json.dumps({"index": 0, "chapter": "Ch1", "text": "Archive record 456 survived."}, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(batch_translate, "probe_api", return_value=(True, "OK")), \
             mock.patch.object(batch_translate, "call_llm", return_value=(None, "HTTP_500")):
            rc_stale = batch_translate.run_pipeline(cdir, out_final, "http://mock", "k", "m2", src_lang="en")
        self.assertEqual(rc_stale, 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
