#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_shenhai.py — shenhai 严肃社科外译中自动化回归测试（纯标准库 unittest）
验证覆盖：
  1. env_check.py 开源跨平台环境体检（零弃用警告、零私路报错）
  2. check.py 社科德文档案正/负例（逗号小数、中文第X章序数归一化、双语术语漂移、脚注、括号）
  3. check.py 单文件俄译中交付门禁（AI寒暄、西里尔残词、英文渗漏、孤立页码、相邻重复行）
  4. clean.py 确定性清洗（PUA 替换、孤立页码剥离、错列表格自动修复）
  5. prep.py 原生 EPUB 解析 + --request JSON 防 Shell 注入 + 语义切块
  6. state.py Hash 增量状态机（plan / record / 中途改词汇表精准检出 glossary_term_mismatch / context 动态术语子集）
  7. names.py (--lang auto) 全书专名与易混项扫描
  8. build_typst.py (book & paper + --request JSON) 实调 Pandoc + Typst 编译真实 PDF 并用 pypdf 校验
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
import zipfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL_ROOT / "scripts"
TMP_BASE = SKILL_ROOT.parent / "_tmp_shenhai_tests"


def run_py(script_name: str, args: list[str]) -> subprocess.CompletedProcess:
    cmd = [sys.executable, str(SCRIPTS / script_name)] + args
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

    def test_02_social_de_archive_gate(self):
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
        good = d / "good.md"
        good.write_text(
            "# 第三章　货币改革\n\n"
            "据帝国经济部档案（BA-MA, RW 19/142），该指数下降 -12.5% 至 1234.56 点，"
            "而赔款委员会声称仅有约 0.4%。[^1]\n\n"
            "[^1]: BA-MA, RW 19/142, Bl. 14.\n",
            encoding="utf-8",
        )
        bad = d / "bad.md"
        bad.write_text(
            "# 第三章　货币改革\n\n"
            "据德国经济部档案（BA-MA, RW 19/142，指数下降至 1234.56 点，赔款委员会指出约 0.4%。[^1]\n",
            encoding="utf-8",
        )

        rg = run_py("check.py", ["--file", str(good), "--source", str(src), "--glossary", str(gloss), "--decimal", "comma", "--lang", "de"])
        self.assertEqual(rg.returncode, 0, msg=rg.stdout)

        rb = run_py("check.py", ["--file", str(bad), "--source", str(src), "--glossary", str(gloss), "--decimal", "comma", "--lang", "de"])
        self.assertEqual(rb.returncode, 3, msg=rb.stdout)
        self.assertIn("双语术语漂移", rb.stdout)
        self.assertIn("数字集合差", rb.stdout)
        self.assertIn("括号未配对", rb.stdout)
        self.assertIn("脚注编号异常", rb.stdout)

    def test_03_russian_delivery_gate(self):
        d = TMP_BASE / "ru_gate"
        d.mkdir(parents=True, exist_ok=True)
        good = d / "good.md"
        good.write_text(
            "# 第一章　红军建制\n\n"
            "全俄中央执行委员会〔ВЦИК〕于 1918 年发布命令，要求各集团军严格核实编制员额。\n",
            encoding="utf-8",
        )
        bad = d / "bad.md"
        bad.write_text(
            "以下是为您翻译的正文：\n\n"
            "24\n\n"
            "该委员会 предусматривалось 要求部队 rigidly 执行命令。\n\n"
            "这是一段超过二十五个字并且紧邻重复出现两次的异常测试长句子用于触发重复行检测。\n"
            "这是一段超过二十五个字并且紧邻重复出现两次的异常测试长句子用于触发重复行检测。\n",
            encoding="utf-8",
        )
        rg = run_py("check.py", ["--file", str(good), "--lang", "ru"])
        self.assertEqual(rg.returncode, 0, msg=rg.stdout)

        rb = run_py("check.py", ["--file", str(bad), "--lang", "ru"])
        self.assertEqual(rb.returncode, 3, msg=rb.stdout)
        self.assertIn("AI寒暄前缀", rb.stdout)
        self.assertIn("未译西里尔残词", rb.stdout)
        self.assertIn("俄译中英文裸词渗漏", rb.stdout)
        self.assertIn("相邻重复长行", rb.stdout)

    def test_04_clean_deterministic(self):
        d = TMP_BASE / "clean_test"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "dirty.md"
        f.write_text(
            "参见\U000f0814档案汇编\U000f0815。\n\n"
            "42\n\n"
            "| 甲 | 乙 | 丙 |\n"
            "|---|---|---|\n"
            "| 1 | 2 |\n",
            encoding="utf-8",
        )
        out = d / "cleaned.md"
        r = run_py("clean.py", [str(f), "--out", str(out)])
        self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
        txt = out.read_text(encoding="utf-8")
        self.assertIn("《档案汇编》", txt)
        self.assertNotIn("\n42\n", txt)
        self.assertIn("| 1 | 2 |  |", txt)

    def test_05_prep_epub_and_request_json(self):
        d = TMP_BASE / "epub_prep"
        d.mkdir(parents=True, exist_ok=True)
        epub = d / "sample's (1946).epub"
        create_minimal_epub(epub)
        out_md = d / "work" / "_底本_semantic.md"
        cdir = d / "work" / "chunks"
        req = d / "request.json"
        req.write_text(
            json.dumps({"source": str(epub), "out_md": str(out_md), "chunks_dir": str(cdir), "max_chars": 150}, ensure_ascii=False),
            encoding="utf-8",
        )
        r = run_py("prep.py", ["--request", str(req)])
        self.assertEqual(r.returncode, 0, msg=r.stdout + r.stderr)
        md_txt = out_md.read_text(encoding="utf-8")
        self.assertIn("# Chapter 1: Archival Evidence", md_txt)
        self.assertIn("> The commission claimed", md_txt)
        self.assertGreaterEqual(len(list(cdir.glob("chunk_*.json"))), 2)

    def test_06_state_incremental_glossary_mismatch_and_context(self):
        d = TMP_BASE / "state_test"
        work = d / "work"
        cdir = work / "chunks"
        odir = work / "trans_p2"
        odir.mkdir(parents=True, exist_ok=True)
        src = d / "src.md"
        src.write_text(
            "# Chapter 1\n\n"
            "The Reparations Commission published the 1946 report.\n\n"
            "# Chapter 2\n\n"
            "The Ministry of Economy reviewed regional trade balances.\n",
            encoding="utf-8",
        )
        run_py("prep.py", ["--source", str(src), "--out-md", str(work / "_底本_semantic.md"), "--chunks-dir", str(cdir), "--max-chars", "120"])

        gloss = d / "本书_词汇表.md"
        gloss.write_text(
            "| 原文 | 中文译名 | 备注 |\n|---|---|---|\n"
            "| Reparations Commission | 赔款委员会 | 机构 |\n"
            "| Ministry of Economy | 经济部 | 机构 |\n",
            encoding="utf-8",
        )
        (odir / "p2_0000.md").write_text("# 第一章\n\n赔款委员会发布了 1946 年报告。\n", encoding="utf-8")
        (odir / "p2_0001.md").write_text("# 第二章\n\n经济部审查了地区贸易差额。\n", encoding="utf-8")

        rr = run_py("state.py", ["record", "--root", str(d), "--all"])
        self.assertEqual(rr.returncode, 0, msg=rr.stdout + rr.stderr)

        # 未改动前：全部 up_to_date
        rp1 = run_py("state.py", ["plan", "--root", str(d), "--json"])
        plan1 = json.loads(rp1.stdout)
        self.assertEqual(plan1["summary"]["up_to_date"], 2)

        # 中途修改词汇表第 1 个词条译名 -> 仅 chunk_0000 应被标为 update (glossary_term_mismatch)，chunk_0001 保持 up_to_date!
        gloss.write_text(
            "| 原文 | 中文译名 | 备注 |\n|---|---|---|\n"
            "| Reparations Commission | 赔偿委员会 | 修订译名 |\n"
            "| Ministry of Economy | 经济部 | 机构 |\n",
            encoding="utf-8",
        )
        rp2 = run_py("state.py", ["plan", "--root", str(d), "--json"])
        plan2 = json.loads(rp2.stdout)
        self.assertEqual(plan2["summary"]["update"], 1)
        self.assertEqual(plan2["summary"]["up_to_date"], 1)
        self.assertIn("glossary_term_mismatch", plan2["chunks"][0]["reasons"])

        # 动态上下文子集打包：chunk_0001 应只命中 Ministry of Economy，不注入 Reparations Commission
        rc = run_py("state.py", ["context", "--root", str(d), "--chunk", "1"])
        self.assertEqual(rc.returncode, 0, msg=rc.stdout + rc.stderr)
        ctx = json.loads(rc.stdout)
        self.assertEqual(ctx["glossary_matched"], 1)
        self.assertIn("Ministry of Economy", ctx["chunk_glossary_subset"])
        self.assertNotIn("Reparations Commission", ctx["chunk_glossary_subset"])

    def test_07_names_auto(self):
        d = TMP_BASE / "names_auto"
        work = d / "work"
        work.mkdir(parents=True, exist_ok=True)
        src = d / "book.md"
        src.write_text(
            "# Chapter 1\n\n"
            "Leon Trotsky and Mikhail Tukhachevskii met in Moscow. Mikhail Tukhachevskii later wrote to Petrograd.\n\n"
            "Leon Trotsky also addressed the committee in Petrograd about the NEP and VTsIK policy.\n",
            encoding="utf-8",
        )
        run_py("prep.py", ["--source", str(src), "--out-md", str(work / "_底本_semantic.md")])
        rn = run_py("names.py", ["--root", str(d), "--lang", "auto"])
        self.assertEqual(rn.returncode, 0, msg=rn.stdout + rn.stderr)
        self.assertTrue((work / "name_candidates.json").is_file())

    def test_08_build_typst_book_and_paper_via_request(self):
        d = TMP_BASE / "typst_build"
        out_dir = d / "out"
        d.mkdir(parents=True, exist_ok=True)
        md = d / "sample.md"
        md.write_text(
            "# 第一章　档案考据与统计\n\n"
            "据档案记录（BA-MA, RW 19/142），1946 年指数变动为 -12.5%，仅约 3 万份材料得以留存。[^1]\n\n"
            "> 引文块测试：各部门必须在 48 小时内上报原始清册，不得擅自篡改数字。\n\n"
            "| 指标 | 1945 年 | 1946 年 |\n"
            "|---|---|---|\n"
            "| 产量指数 | 100.0 | 87.5 |\n\n"
            "[^1]: 联邦军事档案馆，RW 19/142，第 14 页。\n",
            encoding="utf-8",
        )
        for style, trim in (("book", "16k"), ("paper", "a4")):
            req = d / f"req_{style}.json"
            req.write_text(
                json.dumps(
                    {
                        "md": str(md),
                        "out_dir": str(out_dir),
                        "style": style,
                        "trim": trim,
                        "book_title": f"测试样本_{style}",
                        "book_author": "测试作者",
                        "translator": "深海译制",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            r = run_py("build_typst.py", ["--request", str(req)])
            self.assertEqual(r.returncode, 0, msg=f"style={style}\n{r.stdout}\n{r.stderr}")
            pdf = out_dir / f"测试样本_{style}_中译版.pdf"
            self.assertTrue(pdf.is_file() and pdf.stat().st_size > 5000)
            import pypdf
            self.assertGreaterEqual(len(pypdf.PdfReader(str(pdf)).pages), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
