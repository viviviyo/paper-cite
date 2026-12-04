#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cite-manage 回归测试：一个功能一条断言，跑不绿就不许提交。

    python tests/test_cite.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = HERE.parent
sys.path.insert(0, str(PKG / "scripts"))

import citelib  # noqa: E402
import run_case  # noqa: E402

FIX = HERE / "fixtures"
BIB = FIX / "refs.bib"
DOC = FIX / "manuscript.md"

ORDER_BIB = """@article{k1, title={一号文献}, author={甲, 一}, journal={学报}, year={2021}}
@article{k2, title={二号文献}, author={乙, 二}, journal={学报}, year={2022}}
@article{k3, title={三号文献}, author={丙, 三}, journal={学报}, year={2023}}
"""


def load_fixture():
    entries, warns, fmt = citelib.load_library(BIB)
    return entries, warns, fmt


class T1ParseBib(unittest.TestCase):
    def test_counts_and_fields(self):
        e, w, fmt = load_fixture()
        self.assertEqual(fmt, "bibtex")
        self.assertEqual(len(e), 6)
        self.assertTrue(any(x["key"] == "zhang2024layout" for x in e))

    def test_string_macro_expanded(self):
        e, _, _ = load_fixture()
        z = [x for x in e if x["key"] == "zhang2024layout"][0]
        self.assertEqual(z["venue"], "文档分析学报")     # @string{dax=...} 被展开

    def test_doi_normalized(self):
        e, _, _ = load_fixture()
        pre = [x for x in e if x["key"] == "zhang2024layout_preprint"][0]
        self.assertEqual(pre["doi"], "10.1000/dax.2024.03")   # 去 https://doi.org/ 前缀 + 转小写

    def test_page_range_normalized(self):
        e, _, _ = load_fixture()
        z = [x for x in e if x["key"] == "zhang2024layout"][0]
        self.assertEqual(z["pages"], "1-9")            # `1--9` → `1-9`

    def test_missing_fields_warn_not_raise(self):
        e, w = citelib.parse_bib("@article{x, title={只有标题}}")
        self.assertEqual(len(e), 1)
        self.assertTrue(any("author" in x for x in w))
        self.assertTrue(any("year" in x for x in w))

    def test_broken_entry_skipped(self):
        e, w = citelib.parse_bib("@article{no key no comma}")
        self.assertEqual(e, [])
        self.assertTrue(w)


class T2ParseOtherFormats(unittest.TestCase):
    RIS = """TY  - JOUR
AU  - Smith, John
AU  - Li, Xiaoming
TI  - Reading Order Recovery
JO  - Trans. Doc. Anal.
PY  - 2024
VL  - 12
IS  - 3
SP  - 101
EP  - 118
DO  - 10.1000/x.2024
ER  -
"""

    def test_ris(self):
        e, w = citelib.parse_ris(self.RIS)
        self.assertEqual(len(e), 1)
        self.assertEqual(e[0]["title"], "Reading Order Recovery")
        self.assertEqual(len(e[0]["authors"]), 2)
        self.assertEqual(e[0]["pages"], "101-118")
        self.assertEqual(e[0]["type"], "article")
        self.assertEqual(e[0]["doi"], "10.1000/x.2024")

    CNKI = """[1]张三,李四.三栏版面下的阅读顺序恢复方法[J].文档分析学报,2024,3(2):1-9.
[2]王五.复杂版面的表格结构识别研究[J].中文信息学报,2023,37(5):22-31.
"""

    def test_cnki(self):
        e, _ = citelib.parse_cnki(self.CNKI)
        self.assertEqual(len(e), 2)
        self.assertEqual(e[0]["title"], "三栏版面下的阅读顺序恢复方法")
        self.assertEqual(e[0]["year"], "2024")
        self.assertEqual(e[0]["venue"], "文档分析学报")
        self.assertEqual(e[0]["pages"], "1-9")
        self.assertEqual(e[1]["volume"], "37")

    def test_dispatch_and_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.bib"
            p.write_text("@article{a, title={T}, author={A}, year={2020}}", encoding="utf-8")
            e, _, fmt = citelib.load_library(p)
            self.assertEqual((len(e), fmt), (1, "bibtex"))

            q = Path(td) / "y.txt"
            q.write_text("这不是文献库，只是一段说明文字。", encoding="utf-8")
            e2, w2, fmt2 = citelib.load_library(q)
            self.assertEqual((e2, fmt2), ([], "unknown"))


class T3Dedupe(unittest.TestCase):
    def test_merge_by_doi(self):
        e, _, _ = load_fixture()
        m, log, _ = citelib.dedupe(e)
        self.assertEqual(len(m), 5)
        self.assertTrue(log[0]["rule"].startswith("DOI"))
        self.assertEqual(log[0]["confidence"], 1.0)

    def test_merge_keeps_richer_record(self):
        e, _, _ = load_fixture()
        m, log, _ = citelib.dedupe(e)
        kept = [x for x in m if x["key"] == "zhang2024layout"][0]
        self.assertEqual(kept["venue"], "文档分析学报")     # 不是 arXiv preprint
        self.assertEqual(kept["merged_from"], ["zhang2024layout_preprint"])

    def test_refuse_same_author_same_year(self):
        e, _, _ = load_fixture()
        _, _, refused = citelib.dedupe(e)
        r = [x for x in refused if x["candidate"] == "sun2019other"]
        self.assertTrue(r, "同年同姓不同题名必须进入诊断")
        self.assertEqual(r[0]["decision"], "拒绝合并")
        self.assertEqual(r[0]["confidence"], 0.0)

    def test_cross_language_only_suggests(self):
        ents = [
            citelib._mk_entry(key="a", etype="article", title="阅读顺序恢复方法",
                              author="张三", year="2024", venue="", volume="", issue="",
                              pages="", doi="", url="", abstract="", source="t"),
            citelib._mk_entry(key="b", etype="article", title="Reading Order Recovery",
                              author="张三", year="2024", venue="", volume="", issue="",
                              pages="", doi="", url="", abstract="", source="t"),
        ]
        m, log, refused = citelib.dedupe(ents)
        self.assertEqual(len(m), 2, "中英题名不自动合并")
        self.assertEqual(refused[0]["decision"], "建议人工确认")
        self.assertEqual(refused[0]["confidence"], 0.45)

    def test_merge_fills_missing_fields(self):
        ents = [
            citelib._mk_entry(key="full", etype="article", title="A Study of Layout",
                              author="Li, Xiaoming", year="2023", venue="Journal X",
                              volume="3", issue="2", pages="1-9", doi="10.1/x",
                              url="", abstract="", source="t"),
            citelib._mk_entry(key="thin", etype="article", title="A Study of Layout",
                              author="Li, Xiaoming", year="2023", venue="",
                              volume="", issue="", pages="", doi="",
                              url="http://example.org/x", abstract="", source="t"),
        ]
        m, log, _ = citelib.dedupe(ents)
        self.assertEqual(len(m), 1)
        self.assertEqual(m[0]["url"], "http://example.org/x")
        self.assertIn("url", log[0]["fields_filled"])

    def test_merge_reports_conflict(self):
        ents = [
            citelib._mk_entry(key="v1", etype="article", title="Same Title Here",
                              author="Li, X", year="2023", venue="", volume="3",
                              issue="", pages="1-9", doi="10.1/x", url="", abstract="", source="t"),
            citelib._mk_entry(key="v2", etype="article", title="Same Title Here",
                              author="Li, X", year="2023", venue="", volume="4",
                              issue="", pages="11-19", doi="10.1/x", url="", abstract="", source="t"),
        ]
        m, log, _ = citelib.dedupe(ents)
        self.assertEqual(len(m), 1)
        self.assertTrue(any(c["field"] == "volume" for c in log[0]["conflicts"]),
                        "卷号冲突必须留痕，不能静默丢")


class T4Renumber(unittest.TestCase):
    def setUp(self):
        self.entries, _, _ = load_fixture()
        self.m, _, _ = citelib.dedupe(self.entries)

    def test_order_of_first_appearance(self):
        txt = "甲[3]。乙[1]。丙[3,1]。"
        out, log, _, _ = citelib.renumber(txt, self.m)
        self.assertIn("[1]", out)
        self.assertEqual(out.count("[3]"), 0, "3 应被重排为 1")
        self.assertTrue(log)

    def test_range_compressed(self):
        txt = "甲[1]。乙[2]。丙[3]。丁[1,2,3]。"
        out, _, _, _ = citelib.renumber(txt, self.m)
        self.assertIn("[1-3]", out, "连续三篇以上应压成区间")

    def test_adjacent_brackets_merged(self):
        txt = "甲[3][1]。"
        out, _, _, _ = citelib.renumber(txt, self.m)
        self.assertIn("[1,2]", out)
        self.assertNotIn("][", out)

    def test_out_of_range_kept_and_reported(self):
        txt = "甲[9]。"
        out, _, issues, _ = citelib.renumber(txt, self.m)
        self.assertIn("[9]", out, "越界编号保留原样，不静默删除")
        self.assertTrue(any(i["code"] == "cite-out-of-range" for i in issues))

    def test_uncited_entries_appended_not_deleted(self):
        out, _, issues, _ = citelib.renumber("只有一句[1]。", self.m)
        self.assertTrue(any(i["code"] == "uncited-entry" for i in issues))

    def test_no_citation_no_change(self):
        txt = "没有引用的段落。"
        out, log, issues, _ = citelib.renumber(txt, self.m)
        self.assertEqual((out, log, issues), (txt, [], []))


class T5PlaceCitations(unittest.TestCase):
    def setUp(self):
        self.zh, _ = citelib.parse_bib(citelib.SELFTEST_ZH_BIB)

    def test_inserts_at_sentence_end_not_paragraph_end(self):
        doc = "本文方法在三栏 PDF 上的阅读顺序恢复准确率达到 92.4%，显著优于基线。"
        out, ins, _ = citelib.place_citations(doc, self.zh)
        self.assertEqual(len(ins), 1)
        self.assertTrue(out.rstrip().endswith("。"), "引用应插在句末标点之前")
        self.assertIn("基线[", out)

    def test_no_claim_no_insert(self):
        doc = "这是一段普通的背景说明文字，没有任何需要来源支撑的表述。"
        out, ins, _ = citelib.place_citations(doc, self.zh)
        self.assertEqual(ins, [])
        self.assertEqual(out, doc)

    def test_evidence_insufficient_goes_to_pending(self):
        doc = "该方法在所有基准上均取得了最高分，优势非常明显。"
        out, ins, pend = citelib.place_citations(doc, self.zh)
        self.assertEqual(ins, [], "证据不足不硬塞引用")
        self.assertTrue(pend, "要留下待人工记录")

    def test_already_cited_skipped(self):
        doc = "准确率达到 92.4%，显著优于基线[1]。"
        out, ins, _ = citelib.place_citations(doc, self.zh)
        self.assertEqual(ins, [])
        self.assertEqual(out.count("[1]"), 1, "不重复插")

    def test_headings_untouched(self):
        doc = "## 3 方法\n\n准确率达到 92.4%，显著优于基线。"
        out, _, _ = citelib.place_citations(doc, self.zh)
        self.assertIn("## 3 方法\n", out)
        self.assertNotIn("方法[", out)

    def test_blank_lines_preserved(self):
        doc = "第一段。\n\n第二段。\n"
        out, _, _ = citelib.place_citations(doc, self.zh)
        self.assertEqual(out.count("\n\n"), 1)

    def test_empty_library_reports(self):
        out, ins, pend = citelib.place_citations("准确率达到 92.4%。", [])
        self.assertEqual((out, ins), ("准确率达到 92.4%。", []))
        self.assertTrue(pend)


class T6Verify(unittest.TestCase):
    def setUp(self):
        e, _, _ = load_fixture()
        self.m, self.log, self.refused = citelib.dedupe(e)

    def test_bad_doi_is_fatal(self):
        ents = [citelib._mk_entry(key="bad", etype="article", title="T", author="A, B",
                                  year="2024", venue="J", volume="", issue="", pages="",
                                  doi="10.bad/xyz", url="", abstract="", source="t")]
        rep = citelib.verify("[1] 某句。", ents)
        self.assertFalse(rep["passed"])
        self.assertTrue(any(i["code"] == "doi-bad-format" for i in rep["issues"]))

    def test_future_year_flagged(self):
        ents = [citelib._mk_entry(key="f", etype="article", title="T", author="A, B",
                                  year="2999", venue="J", volume="", issue="", pages="",
                                  doi="", url="", abstract="", source="t")]
        rep = citelib.verify("[1] 某句。", ents, this_year=2026)
        self.assertTrue(any(i["code"] == "year-future" for i in rep["issues"]))

    def test_out_of_range(self):
        rep = citelib.verify("[1][9] 越界。", self.m)
        self.assertFalse(rep["passed"])

    def test_uncited_reported(self):
        rep = citelib.verify("[1] 只有一条。", self.m)
        self.assertTrue(any(i["code"] == "uncited-entry" for i in rep["issues"]))

    def test_reflist_labels_not_counted_as_citation(self):
        txt = "[1] 第一条。\n\n## 参考文献\n\n[1] 张三. 三栏版面下的阅读顺序恢复方法[J]. 学报, 2024.\n"
        rep = citelib.verify(txt, self.m[:1])
        self.assertFalse(any(i["code"] == "claim-ref-mismatch" for i in rep["issues"]),
                         "文表行首编号不该被当成引用点做主题比对")

    def test_refused_merge_surfaces(self):
        """拒合并本身不需要人工；只有「建议人工确认」那类才升级成告警。"""
        ents = [
            citelib._mk_entry(key="a", etype="article", title="阅读顺序恢复方法",
                              author="张三", year="2024", venue="", volume="", issue="",
                              pages="", doi="", url="", abstract="", source="t"),
            citelib._mk_entry(key="b", etype="article", title="Reading Order Recovery",
                              author="张三", year="2024", venue="", volume="", issue="",
                              pages="", doi="", url="", abstract="", source="t"),
        ]
        _, _, refused = citelib.dedupe(ents)
        rep = citelib.verify("[1] 某句。", ents, refused)
        self.assertTrue(any(i["code"] == "merge-needs-human" for i in rep["issues"]))

    def test_outright_refusal_is_not_a_warning(self):
        rep = citelib.verify("[1] 某句。", self.m, self.refused)
        self.assertFalse(any(i["code"] == "merge-needs-human" for i in rep["issues"]),
                         "已判定的拒合并不该反复弹告警")


class T7Format(unittest.TestCase):
    def setUp(self):
        e, _, _ = load_fixture()
        self.m, _, _ = citelib.dedupe(e)
        self.z = [x for x in self.m if x["key"] == "zhang2024layout"][0]

    def test_gbt(self):
        s = citelib.format_ref(self.z, "gbt", 1)
        self.assertTrue(s.startswith("[1]"))
        self.assertIn("[J]", s)
        self.assertIn("2024", s)
        self.assertIn("DOI", s)

    def test_apa(self):
        s = citelib.format_ref(self.z, "apa", 1)
        self.assertIn("(2024)", s)
        self.assertIn("https://doi.org/10.1000/dax.2024.03", s)

    def test_thesis_carries_address(self):
        t = [x for x in self.m if x["key"] == "zhao2022gnn"][0]
        s = citelib.format_ref(t, "gbt", 3)
        self.assertIn("[D]", s)
        self.assertIn("北京", s)

    def test_key_style(self):
        s = citelib.format_ref(self.z, "key", 1)
        self.assertTrue(s.startswith("[zhang2024layout]"))


class T8SplitAndDocx(unittest.TestCase):
    def test_split_ref_section(self):
        txt = "# T\n\n正文一句。\n\n## 参考文献\n\n[1] 甲. 乙[J]. 丙, 2020.\n"
        body, has, n = run_case.split_ref_section(txt)
        self.assertTrue(has)
        self.assertEqual(n, 1)
        self.assertNotIn("参考文献", body)
        self.assertIn("正文一句", body)

    def test_no_ref_section(self):
        body, has, n = run_case.split_ref_section("# T\n\n只有正文。\n")
        self.assertFalse(has)
        self.assertEqual(n, 0)

    def test_read_docx(self):
        ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        xml = (f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{ns}"><w:body>'
               '<w:p><w:r><w:t>第一段正文</w:t></w:r></w:p>'
               '<w:p><w:r><w:t>第二段正文</w:t></w:r></w:p>'
               '</w:body></w:document>')
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.docx"
            with zipfile.ZipFile(p, "w") as z:
                z.writestr("word/document.xml", xml)
            txt = run_case.read_docx(p)
        self.assertIn("第一段正文", txt)
        self.assertIn("第二段正文", txt)

    def test_looks_like_library_does_not_eat_manuscript(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertFalse(run_case.looks_like_library(DOC, text),
                         ".md 稿件不能被误判成文献库")
        self.assertTrue(run_case.looks_like_library(BIB, BIB.read_text(encoding="utf-8")))


class T9RunCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cm_"))
        self.out = self.tmp / "out"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_end_to_end(self):
        res = run_case.run(FIX, self.out, self.out / ".work")
        self.assertEqual(res["status"], "ok")
        self.assertTrue((self.out / "result.json").exists())
        self.assertTrue((self.out / "manuscript_cited.md").exists())
        self.assertTrue((self.out / "references.md").exists())
        self.assertTrue(res["references"])
        self.assertEqual(len(res["references"]), 5)

    def test_reference_list_follows_citation_order(self):
        """正文先引 [3] 再引 [1]：重排后表首条必须是「三号文献」。

        这条断言曾经写成了恒真形式（`in_tail.issubset(in_body | in_tail)`），
        把「表按原序生成、正文按新号走」的真 bug 盖了过去。现在按身份对账。
        """
        d = self.tmp / "order"
        d.mkdir()
        (d / "paper.md").write_text(
            "# T\n\n甲方法显示提升了 12%[3]。乙方法显示提升了 9%[1]。\n\n"
            "## 参考文献\n\n[1] 甲. 一号文献[J]. 学报, 2021.\n"
            "[2] 乙. 二号文献[J]. 学报, 2022.\n[3] 丙. 三号文献[J]. 学报, 2023.\n",
            encoding="utf-8")
        (d / "lib.bib").write_text(ORDER_BIB, encoding="utf-8")
        res = run_case.run(d, self.out, self.out / ".work")

        self.assertIn("三号文献", res["references"][0], "表首条应是正文第一处引用的文献")
        self.assertIn("一号文献", res["references"][1])
        self.assertIn("二号文献", res["references"][2])
        txt = (self.out / "manuscript_cited.md").read_text(encoding="utf-8")
        self.assertLess(txt.index("[3]".replace("[3]", "提升了 12%[1]")),
                        txt.index("提升了 9%[2]"), "正文也要按新号排")

    def test_renumber_returns_ordered_entries(self):
        ents = [{"key": f"k{i}", "title": f"T{i}", "type": "article", "authors": [],
                 "year": "2020", "venue": "", "volume": "", "issue": "", "pages": "",
                 "doi": "", "url": "", "abstract": "", "source": "t"} for i in (1, 2, 3)]
        _, _, _, ordered = citelib.renumber("甲[3]。乙[1]。", ents)
        self.assertEqual([e["key"] for e in ordered], ["k3", "k1", "k2"])

    def test_identity_check_catches_misaligned_table(self):
        ents = [{"key": f"k{i}", "title": f"T{i}"} for i in (1, 2, 3)]
        placed = "甲[3]。乙[1]。"
        wrong = [ents[0], ents[1], ents[2]]        # 故意按原序
        self.assertEqual(run_case._identity_check(placed, wrong, ents), [1, 2, 3])
        right = [ents[2], ents[0], ents[1]]
        self.assertEqual(run_case._identity_check(placed, right, ents), [])

    def test_change_log_and_evidence(self):
        res = run_case.run(FIX, self.out, self.out / ".work")
        acts = {c["action"] for c in res["change_log"]}
        self.assertIn("renumber", acts)
        self.assertIn("merge", acts)
        self.assertIn("insert-citation", acts)
        self.assertEqual(res["evidence"]["n_entries_raw"], 6)
        self.assertEqual(res["evidence"]["n_entries_final"], 5)

    def test_empty_dir_fails_honestly(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        res = run_case.run(empty, self.out, self.out / ".work")
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["uncertainty"])
        d = json.loads((self.out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(d["status"], "failed")

    def test_manuscript_without_bib_falls_back(self):
        only_doc = self.tmp / "doconly"
        only_doc.mkdir()
        shutil.copy(DOC, only_doc / "manuscript.md")
        res = run_case.run(only_doc, self.out, self.out / ".work")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["evidence"]["library_format"], "manuscript")
        self.assertTrue(any("独立文献库" in u for u in res["uncertainty"]))
        self.assertGreaterEqual(res["evidence"]["n_entries_final"], 3)

    def test_explicit_out_used(self):
        target = self.tmp / "explicit"
        run_case.run(FIX, target, target / ".work")
        self.assertTrue((target / "result.json").exists())


class T10ResourceLimits(unittest.TestCase):
    """赛制硬限制：≤50 个 UTF-8 文本文件、单文件 ≤500KB、总量 ≤2MB、无符号链接。"""

    def test_package_limits(self):
        files = [p for p in PKG.rglob("*") if p.is_file()
                 and not any(x in p.parts for x in (".git", "_run", "__pycache__"))]
        self.assertLessEqual(len(files), 50, f"文件数 {len(files)} 超限")
        total = 0
        for p in files:
            size = p.stat().st_size
            self.assertLessEqual(size, 500 * 1024, f"{p.name} 单文件超 500KB")
            total += size
            self.assertFalse(p.is_symlink(), f"{p} 是符号链接")
        self.assertLessEqual(total, 2 * 1024 * 1024, "总量超 2MB")

    def test_no_binary_fixtures(self):
        for p in (PKG / "tests").rglob("*"):
            if p.is_file():
                self.assertIn(p.suffix.lower(), {".py", ".md", ".bib", ".ris", ".txt", ".json"},
                              f"{p.name} 不是文本资源，平台预检会拦")


class MirrorTest(unittest.TestCase):
    """平台扫的是 /app/outputs 与 /workspace/outputs，交付物必须镜像过去。"""

    def _roots(self):
        base = Path(tempfile.mkdtemp())
        main = base / "app" / "output"
        alt1 = base / "app" / "outputs"
        alt2 = base / "workspace" / "outputs"
        for d in (main, alt1.parent, alt2.parent):
            d.mkdir(parents=True, exist_ok=True)
        return main, alt1, alt2

    def test_mirrored_to_other_roots(self):
        main, alt1, alt2 = self._roots()
        main.mkdir(parents=True, exist_ok=True)
        (main / "result.json").write_text('{"status":"ok"}', encoding="utf-8")
        done = run_case.mirror_outputs(main, (str(main), str(alt1), str(alt2)))
        self.assertEqual(len(done), 2)
        self.assertEqual((alt2 / "result.json").read_text(encoding="utf-8"), '{"status":"ok"}')

    def test_missing_parent_skipped(self):
        main, _, _ = self._roots()
        main.mkdir(parents=True, exist_ok=True)
        (main / "result.json").write_text("{}", encoding="utf-8")
        ghost = main.parent / "nodir" / "deep"
        self.assertEqual(run_case.mirror_outputs(main, (str(ghost),)), [])
        self.assertFalse(ghost.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
