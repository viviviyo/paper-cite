#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_case.py — 写作04（参考文献与引用管理）平台入口

  python scripts/run_case.py                    # 自动探测输入，写到题面规定的 /app/output
  python scripts/run_case.py --input some_dir --out some_out

链路（顺序是设计出来的，不是随手排的）：

    读稿件 + 读文献库
      → 去重归并（先把文献表清干净，后面编号才不会白排）
      → 引用插入（只给真缺来源的论断句插，找不到证据就进待办）
      → 编号重排（正文标记与文末列表一起动，最后做，保证两边同步）
      → 一致性核验（范围、DOI、年份、论断与主题）
      → 落盘 result.json + 可继续编辑的稿件 + 文献表 + 变更记录

每一步的中间结果都写文件，任何一步失败都能从半成品继续，不必从头跑。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import citelib  # noqa: E402

#: 题面（task.md / Runtime contract）规定的路径，逐字照抄
OUTPUT_PRIMARY = Path("/app/output")
OUTPUT_FALLBACK = ("/app/outputs", "/workspace/outputs")
INPUT_ROOTS = ("/input", "/app/input", "/app/work", "/app/data", "/workspace/input",
               "/workspace", "/mnt/data", "/data", "/app", ".")

SKIP_NAMES = {"task.md", "readme.md", "skill.md", "case.json", "input.json",
              "task.json", "config.json", "resources.yaml", "result.json"}
LIB_SUFFIX = {".bib", ".bibtex", ".ris", ".enw", ".json"}
DOC_SUFFIX = {".md", ".markdown", ".txt", ".tex", ".docx"}
REF_HEAD = re.compile(r"^\s*(#{1,3}\s*)?(参考文献|references?|bibliography|文献表)\b", re.I)
#: 稿件里自带的参考文献条目行，形如 `[1] 张三. 标题[J]. 期刊, 2024.`
REF_LINE = re.compile(r"^\s*\[(\d+)\]\s*(.+)$")


def split_ref_section(text: str) -> tuple[str, bool, int]:
    """把正文与文末参考文献表切开。

    为什么要切：直接在整篇文本上重排编号，文献表里的 `[4] 张三…` 会被就地改成 `[1] 张三…`，
    但行的顺序没动——结果正文按新号走、文表按旧序排，正好制造出本题要消灭的
    「正文—参考文献不一致」。正确做法是：正文重排完，旧表整段丢弃，用重排后的表替换。

    返回 (正文, 是否找到文献表, 旧表条目数)。
    """
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if REF_HEAD.match(ln):
            n_old = sum(1 for x in lines[i + 1:] if REF_LINE.match(x))
            return "\n".join(lines[:i]).rstrip() + "\n", True, n_old
    return text, False, 0


# --------------------------------------------------------------------------
# 路径与输入探测
# --------------------------------------------------------------------------

def _writable(p: Path) -> bool:
    """只在父目录已存在时认定可写。少了这一条，Windows 会把 `/app` 解成 `C:/app` 乱建。"""
    if not p.parent.is_dir():
        return False
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def pick_output(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    if _writable(OUTPUT_PRIMARY):
        return OUTPUT_PRIMARY
    for cand in OUTPUT_FALLBACK:
        if _writable(Path(cand)):
            return Path(cand)
    return Path("outputs")


def mirror_outputs(outdir: Path, roots: tuple[str, ...] | None = None) -> list[str]:
    """把交付物镜像到其余候选输出根。

    平台验收侧实际扫的根是 /app/outputs 与 /workspace/outputs，不是 /app/output。
    只在父目录已存在时启用，避免 Windows 把 /app 解析成 C:/app 到处乱建目录。
    """
    done: list[str] = []
    for cand in (roots if roots is not None else OUTPUT_FALLBACK):
        d = Path(cand)
        if d == outdir or not d.parent.exists():
            continue
        try:
            d.mkdir(parents=True, exist_ok=True)
            for f in sorted(outdir.iterdir()):
                if f.is_file():
                    (d / f.name).write_bytes(f.read_bytes())
            done.append(str(d))
        except OSError:
            continue
    return done


def _candidates(root: Path, depth: int = 2) -> list[Path]:
    out = []
    for pat in ("*", "*/*"):
        out.extend(sorted(root.glob(pat)))
    return [p for p in out if p.is_file() and p.name.lower() not in SKIP_NAMES]


def discover_input(explicit: str | None) -> tuple[Path, str]:
    if explicit:
        return Path(explicit), "显式指定"
    for cand in INPUT_ROOTS:
        root = Path(cand)
        if not root.is_dir():
            continue
        for pat in ("case.json", "*/case.json"):
            hits = sorted(root.glob(pat))
            if hits:
                return hits[0].parent, f"{cand} 下找到 {hits[0].name}"
    for cand in INPUT_ROOTS:
        root = Path(cand)
        if not root.is_dir():
            continue
        if [p for p in _candidates(root) if p.suffix.lower() in DOC_SUFFIX | LIB_SUFFIX]:
            return root, f"{cand} 下有稿件/文献库"
    for cand in INPUT_ROOTS:
        if Path(cand).is_dir():
            return Path(cand), "未找到案例文件，退回首个候选根"
    return Path("."), "退回当前目录"


def read_docx(path: Path) -> str:
    """Word 稿件：直接读 word/document.xml，不依赖 python-docx。"""
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml")
    except Exception as e:
        raise RuntimeError(f"docx 读取失败：{type(e).__name__}: {e}")
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml)
    paras = []
    for p in root.iter(f"{ns}p"):
        paras.append("".join(t.text or "" for t in p.iter(f"{ns}t")))
    return "\n\n".join(x for x in paras if x.strip())


def read_text(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        return read_docx(path)
    return path.read_text(encoding="utf-8", errors="ignore")


def looks_like_library(path: Path, text: str) -> bool:
    """判断一个文件是文献库还是稿件。

    先按后缀定，再按内容兜底。顺序很重要：稿件里也有 `[J]` `[1]` 这类字符，
    如果先跑内容嗅探，.md 稿件会被误判成 CNKI 文献表，正文就没了。
    """
    suf = path.suffix.lower()
    if suf in (".bib", ".bibtex", ".ris", ".enw"):
        return True
    if suf == ".json":
        return bool(re.search(r'"(title|entries|references)"', text[:4000]))
    if suf in (".md", ".markdown", ".tex", ".docx"):
        return False                       # 稿件形态，一律当正文
    head = text[:6000]
    if re.search(r"@\w+\s*[{(]", head) or re.search(r"^TY\s{1,2}-\s", head, re.M):
        return True
    if re.search(r"\[[JCMDR]\]", head) and len(re.findall(r"\[\d+\]", head)) >= 3:
        return True
    return False


def split_inputs(files: list[Path]) -> tuple[Path | None, Path | None, list[str]]:
    doc = lib = None
    notes = []
    for p in files:
        try:
            text = read_text(p) if p.suffix.lower() != ".json" else p.read_text(
                encoding="utf-8", errors="ignore")
        except Exception as e:
            notes.append(f"跳过 {p.name}：{type(e).__name__}")
            continue
        if looks_like_library(p, text):
            if lib is None:
                lib = p
            continue
        if p.suffix.lower() in DOC_SUFFIX and doc is None:
            doc = p
    return doc, lib, notes


# --------------------------------------------------------------------------
# 稿件自带的参考文献表（没有独立文献库时的降级来源）
# --------------------------------------------------------------------------

def refs_from_manuscript(text: str) -> tuple[list[dict], str]:
    """从稿件末尾的「参考文献」节反推文献库。

    这是降级路径：只有正文和文献表、没有 .bib 时用。解析粗但不会错到编造——
    解析不出的条目会原样保留在文献表里，并标 uncertainty。
    """
    lines = text.splitlines()
    start = None
    for i, ln in enumerate(lines):
        if REF_HEAD.match(ln):
            start = i
            break
    if start is None:
        return [], text
    entries, keep = [], []
    for ln in lines[start + 1:]:
        m = REF_LINE.match(ln)
        if not m:
            keep.append(ln)
            continue
        body = m.group(2).strip()
        entries.append(citelib._mk_entry(
            key=f"m{m.group(1)}", etype="misc",
            title=_guess_title(body), author=_guess_authors(body),
            year=(re.search(r"(?:19|20)\d{2}", body) or [""])[0],
            venue="", volume="", issue="", pages="",
            doi=(re.search(r"(10\.\d{4,9}/[^\s.]+)", body) or [""])[0],
            url="", abstract="", source="manuscript",
        ))
    return entries, "\n".join(lines[:start + 1] + keep)


def _guess_authors(body: str) -> str:
    m = re.match(r"^([^.。]{2,80})[.。]", body)
    if not m:
        return ""
    head = m.group(1)
    if re.search(r"[\u4e00-\u9fff]", head):
        return " and ".join(x.strip() for x in re.split(r"[,，、]\s*", head) if x.strip())
    return head.replace(",", " and") if "," in head and " and " not in head else head


def _guess_title(body: str) -> str:
    m = re.match(r"^[^.。]{2,80}[.。]\s*([^\[\]]{4,180})", body)
    return (m.group(1) if m else body[:120]).strip(" .。[]")


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------

def run(indir: Path, outdir: Path, workdir: Path) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    workdir.mkdir(parents=True, exist_ok=True)

    case = {}
    for name in ("case.json", "input.json", "task.json"):
        if (indir / name).exists():
            try:
                case = json.loads((indir / name).read_text(encoding="utf-8"))
            except Exception:
                case = {}
            break
    case_id = str(case.get("case_id") or case.get("id") or indir.name or "case-unknown")
    contract = case.get("output_contract") or {}
    if isinstance(contract, list):
        contract = {str(k): "" for k in contract}

    task = ""
    for name in ("task.md", "TASK.md"):
        if (indir / name).exists():
            task = (indir / name).read_text(encoding="utf-8", errors="ignore")
            break

    files = _candidates(indir)
    doc_path, lib_path, notes = split_inputs(files)
    uncertainty: list[str] = list(notes)
    status = "ok"

    if doc_path is None:
        res = {"case_id": case_id, "status": "failed",
               "uncertainty": ["输入目录里找不到可识别的稿件（.md/.txt/.tex/.docx）"] + notes,
               "manuscript_cited": "", "references": []}
        (outdir / "result.json").write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        return res

    raw = read_text(doc_path)
    workdir.joinpath("manuscript.source.txt").write_text(raw, encoding="utf-8")
    print(f"[输入] 稿件 {doc_path.name}（{len(raw)} 字符）")

    # ---- 1. 文献库：优先独立文件，否则从稿件文献表反推 ----
    lib_format = "manuscript"
    if lib_path is not None:
        entries, warns, lib_format = citelib.load_library(lib_path)
        uncertainty.extend(warns[:8])
        print(f"[文献库] {lib_path.name}（{lib_format}）原始 {len(entries)} 条")
        body = raw
    else:
        entries, body = refs_from_manuscript(raw)
        uncertainty.append("输入里没有独立文献库文件，改为解析稿件末尾的参考文献表；"
                           "字段精度低于 .bib/.ris，卷期页可能缺失。")
        print(f"[文献库] 无独立文件，从稿件文献表反推 {len(entries)} 条")

    if not entries:
        uncertainty.append("未能获得任何文献记录：不生成引用编号，只做编号与格式核验。")
        status = "partial"

    # ---- 2. 收得净：去重归并 ----
    merged, merge_log, merge_refused = citelib.dedupe(entries)
    workdir.joinpath("merge_log.json").write_text(
        json.dumps({"merged": merge_log, "refused": merge_refused}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    print(f"[去重] {len(entries)} → {len(merged)} 条，合并 {len(merge_log)} 组，"
          f"拒合并 {sum(1 for r in merge_refused if r['decision'] == '拒绝合并')} 组")

    # ---- 3. 挂得对：给缺来源的论断句插引用 ----
    is_tex = doc_path.suffix.lower() == ".tex"
    main_part, has_ref_section, n_old_refs = split_ref_section(body)
    if has_ref_section and n_old_refs:
        print(f"[切分] 正文与旧文献表分离（旧表 {n_old_refs} 条，将整体替换为重排后的表）")
    before_marks = len(citelib.scan_citations(main_part))
    placed, inserts, pending = citelib.place_citations(main_part, merged)
    print(f"[插入] 新增引用 {len(inserts)} 处，待人工 {len(pending)} 句")

    # ---- 4. 编得顺：正文与文献表一起重排 ----
    final_body, renum_log, renum_issues, ordered = citelib.renumber(placed, merged)
    after_marks = len(citelib.scan_citations(final_body))
    print(f"[重排] 引用点 {before_marks} → {after_marks}（新增 {after_marks - before_marks}），"
          f"编号改写 {len(renum_log)} 处")

    # ---- 5. 文表重建：编号、顺序、格式一次对齐 ----
    # 关键：用 renumber 返回的 ordered，不是原始 merged。
    # 正文 `[1]` 指第一个被引用的文献，表里第 1 条就必须是它。
    refs = [citelib.format_ref(e, "gbt", i) for i, e in enumerate(ordered, start=1)]
    ref_md = "# 参考文献\n\n" + "\n\n".join(refs) + "\n"
    if len(ordered) != len(merged) or [e.get("key") for e in ordered] != \
            [e.get("key") for e in merged]:
        uncertainty.append("文献表已按正文首次引用顺序重排（顺序与原始文献库不同），"
                           "这是顺序编码制的正确形态。")
    if is_tex:
        final_text = final_body          # .tex 的 \bibitem 结构不擅自改，交给人工
        if has_ref_section:
            uncertainty.append("稿件为 LaTeX：正文 \\cite 已按文献库顺序重排，"
                               "但 \\bibitem 段落未替换，需在编译前同步。")
    else:
        final_text = final_body.rstrip() + "\n\n## 参考文献\n\n" + "\n\n".join(refs) + "\n"

    # 落地前最后一道自检：正文每个 n 号对应的条目，必须和表里第 n 条是同一条
    mismatch_idx = _identity_check(placed, ordered, merged)
    if mismatch_idx:
        status = "partial"
        uncertainty.append("正文编号与文献表身份不一致的编号：" +
                           "、".join(str(i) for i in mismatch_idx))

    # ---- 6. 对得上：核验 ----
    rep = citelib.verify(final_text, merged, merge_refused, this_year=_this_year())
    if rep["n_fatal"]:
        status = "partial"
        uncertainty.append(f"存在 {rep['n_fatal']} 条致命问题（见 verification.issues 的 F 级），"
                           f"已保留原文未强行改动。")

    # ---- 7. 落盘 ----
    (outdir / "references.md").write_text(ref_md, encoding="utf-8")

    cited_path = outdir / "manuscript_cited.md"
    cited_path.write_text(final_text, encoding="utf-8")

    change_log = (
        [{"action": "merge", "kept": m["kept"], "merged": m["merged"],
          "rule": m["rule"], "confidence": m["confidence"]} for m in merge_log]
        + [{"action": "insert-citation", "sentence": i["sentence"], "key": i["key"],
            "score": i["score"], "reason": i["reason"]} for i in inserts]
        + [{"action": "renumber", "from": r["from"], "to": r["to"], "reason": r["reason"]}
           for r in renum_log]
    )

    if not inserts and pending:
        uncertainty.append(f"有 {len(pending)} 句论断找不到足够证据，未插入引用（见 pending_advice）。")
    if renum_issues:
        uncertainty.extend([i["msg"] for i in renum_issues][:6])

    res = {
        "case_id": case_id,
        "status": status,
        "task_excerpt": task[:300],
        "manuscript_cited": final_text,
        "manuscript_markdown": final_text,
        "references": refs,
        "reference_list_markdown": ref_md,
        "citations": inserts,
        "citation_mapping": [{"from": r["from"], "to": r["to"]} for r in renum_log],
        "merge_log": merge_log,
        "merge_refused": merge_refused,
        "verification": rep,
        "change_log": change_log,
        "pending_advice": pending[:20],
        "uncertainty": uncertainty,
        "evidence": {
            "source_manuscript": doc_path.name,
            "source_library": lib_path.name if lib_path else "(稿件内文献表)",
            "library_format": lib_format,
            "n_entries_raw": len(entries),
            "n_entries_final": len(merged),
            "n_citation_points": after_marks,
            "inserted": len(inserts),
        },
        "artifacts": ["manuscript_cited.md", "references.md", ".work/merge_log.json"],
    }

    # 题面要求 result.json 带齐 output_contract 的每个字段；别名表覆盖常见叫法
    alias = {
        "manuscript": "manuscript_cited", "paper": "manuscript_cited",
        "draft": "manuscript_cited", "document": "manuscript_cited",
        "text": "manuscript_cited", "polished": "manuscript_cited",
        "manuscript_cited": "manuscript_cited", "manuscript_markdown": "manuscript_cited",
        "references": "references", "bibliography": "references", "refs": "references",
        "reference_list": "references", "reference_list_markdown": "reference_list_markdown",
        "citations": "citations", "citation_records": "citations",
        "merge_log": "merge_log", "dedup": "merge_log",
        "check": "verification", "verification": "verification",
        "self_check": "verification",
        "changes": "change_log", "change_log": "change_log", "diff": "change_log",
        "evidence": "evidence", "sources": "evidence",
        "uncertainty": "uncertainty", "limitations": "uncertainty",
        "status": "status", "case_id": "case_id",
    }
    missing = []
    for k in contract:
        src = alias.get(str(k).lower())
        if src and res.get(src) is not None:
            res[k] = res[src]
        else:
            res[k] = None
            missing.append(str(k))
    if missing:
        uncertainty.append("output_contract 字段未能自动填充：" + "、".join(missing))
    res["case_id"] = case_id
    res["status"] = status

    (outdir / "result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2),
                                        encoding="utf-8")
    return res


def _this_year() -> int:
    import datetime
    return datetime.date.today().year


def _identity_check(placed: str, ordered: list[dict], merged: list[dict]) -> list[int]:
    """落地前最后一道闸：文献表第 n 条，必须是正文 `[n]` 真正指向的那条。

    这是本项目踩过的最贵的一个坑——`renumber()` 算出了新顺序却没人用它，
    正文按新号走、文表按旧序排，编号连续、格式漂亮、内容全错。
    所以这里不复用 renumber 的内部状态，而是从「插入后的文本」重新推一遍顺序，
    再和实际写进文献表的 ordered 对账。
    """
    seen: list[int] = []
    for _s, _e, nums, _r in citelib.scan_citations(placed):
        for k in nums:
            if isinstance(k, int) and 1 <= k <= len(merged) and k not in seen:
                seen.append(k)
    expected = [merged[k - 1].get("key") for k in seen]
    expected += [e.get("key") for i, e in enumerate(merged, 1) if i not in seen]
    got = [e.get("key") for e in ordered]
    return [i + 1 for i, (a, b) in enumerate(zip(expected, got)) if a != b]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="写作04 平台入口：稿件 + 文献库 → 引用整理成品")
    ap.add_argument("--input", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--work", default=None)
    a = ap.parse_args(argv)

    indir, why = discover_input(a.input)
    outdir = pick_output(a.out)
    workdir = Path(a.work) if a.work else (outdir / ".work")
    print(f"[探测] 输入 {indir}（{why}）→ 输出 {outdir}")

    res = run(indir, outdir, workdir)
    if not a.out:
        mirrored = mirror_outputs(outdir)
        if mirrored:
            print(f"[镜像] 另存一份到 {', '.join(mirrored)}")
    ev = res.get("evidence", {})
    print(f"✓ result.json  status={res['status']}  case_id={res['case_id']}")
    print(f"  文献 {ev.get('n_entries_raw')} → {ev.get('n_entries_final')} 条｜"
          f"引用点 {ev.get('n_citation_points')} 处｜新增 {ev.get('inserted')} 处｜"
          f"核验 F{res.get('verification', {}).get('n_fatal', 0)}/"
          f"W{res.get('verification', {}).get('n_warning', 0)}")
    for u in res.get("uncertainty", [])[:6]:
        print("  ! " + u)
    return 0 if res["status"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
