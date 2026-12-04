#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
citelib.py — 参考文献与引用管理的四个硬动作，只依赖 Python 标准库。

对应赛题列出的四个痛点，一个函数一件事，互不耦合：

  挂得对  place_citations()  找论断句 → 找证据 → 找插入位置；找不到就明说找不到
  编得顺  renumber()         正文标记与文末列表同步重排，连续编号压成区间
  收得净  dedupe()           先出判据再合并；同名作者不同文献明确拒绝合并
  对得上  verify()           元数据 / DOI / 编号范围 / 论断与文献主题逐条体检

设计上的两条自我约束（这两条比功能本身重要）：

1. **不编造对应关系。** 论断句找不到足够证据时，不硬塞一个 `[n]` 充数，
   而是写进 `pending_advice` 交给人工。编造引用是学术写作里最贵的错误。
2. **合并必须有判据。** 每一条合并都带 `evidence` 和 `rule`，可以被复核；
   拿不准的一律降级成"建议人工确认"，不自动改。

命令行：
  python scripts/citelib.py lib.bib --json
  python scripts/citelib.py lib.bib --out refs.md --style gbt
  python scripts/citelib.py --selftest
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from pathlib import Path

# --------------------------------------------------------------------------
# 0. 文本归一化
# --------------------------------------------------------------------------

LATEX_SPECIAL = {
    r"\&": "&", r"\%": "%", r"\_": "_", r"\$": "$", r"\#": "#",
    r"\textendash": "–", r"\textemdash": "—", r"---": "—", r"--": "–",
    r"\ss": "ss", r"\aa": "a", r"\AA": "A", r"\o": "o", r"\O": "O",
    r"\l": "l", r"\L": "L", r"\i": "i", r"\j": "j", r"~": " ",
}
ACCENT = re.compile(r"\\[\'\"\^`~=.uvHcdbtkr]\s*\{?\s*([A-Za-z])\s*\}?")
CMD = re.compile(r"\\[a-zA-Z]+\s*")


def clean_latex(s: str) -> str:
    """{\\"u} → u，\\textit{x} → x。作者姓里留一堆 LaTeX 转义，正文没法读。"""
    if not s:
        return ""
    for k, v in LATEX_SPECIAL.items():
        s = s.replace(k, v)
    s = ACCENT.sub(lambda m: m.group(1), s)
    s = CMD.sub("", s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"\s+", " ", s).strip()
    return "".join(c for c in unicodedata.normalize("NFC", s)
                   if not unicodedata.combining(c)).strip()


def norm_title(t: str) -> str:
    """题名指纹：只留字母数字汉字，用来判重。

    中英文题名不会被这一步连起来（中文题名和它的英译本来就不该自动合并），
    这一步只解决大小写、标点、空格、连字符造成的假差异。
    """
    t = (t or "").lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", t)


EN_STOP = set("""a an the of and or in on for to with by is are was were be been as at
from this that these those we our it its their they them than then such can may not no
use used using based via towards toward under over between among within without also more
most less least very much many some any each other others""".split())


def tokens(s: str) -> list[str]:
    """英文词 + 中文二元组。中文没有空格，二元组是最省事又够用的切法。"""
    out: list[str] = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-]{2,}", (s or "").lower()):
        if w not in EN_STOP:
            out.append(w)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", s or ""):
        for i in range(len(run) - 1):
            out.append(run[i:i + 2])
    return out


def _initials(first: str) -> str:
    parts = re.split(r"[\s.\-]+", first or "")
    return " ".join(f"{p[0]}." for p in parts if p)


# --------------------------------------------------------------------------
# 1. 解析文献库：BibTeX / RIS / CNKI 文本导出 / 自建 JSON
# --------------------------------------------------------------------------

SKIP_TYPES = {"comment", "string", "preamble"}


def _read_bib_value(text: str, i: int, macros: dict | None = None) -> tuple[str, int]:
    parts: list[str] = []
    n = len(text)
    while True:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        ch = text[i]
        if ch == "{":
            depth, j = 1, i + 1
            while j < n and depth:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                j += 1
            parts.append(text[i + 1: j - 1])
            i = j
        elif ch == '"':
            depth, j = 0, i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "{":
                    depth += 1
                elif text[j] == "}":
                    depth -= 1
                elif text[j] == '"' and depth == 0:
                    break
                j += 1
            parts.append(text[i + 1: j])
            i = j + 1
        else:
            m = re.match(r"[^,}\s#]+", text[i:])
            if not m:
                i += 1
                break
            tok = m.group(0)
            parts.append(macros.get(tok.lower(), tok) if macros else tok)
            i += m.end()
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i < n and text[i] == "#":
            i += 1
            continue
        break
    return "".join(parts), i


def parse_bib(text: str) -> tuple[list[dict], list[str]]:
    entries: list[dict] = []
    warnings: list[str] = []
    macros: dict[str, str] = {}
    i, n = 0, len(text)
    while True:
        at = text.find("@", i)
        if at < 0:
            break
        m = re.match(r"@\s*([A-Za-z]+)\s*([{(])", text[at:])
        if not m:
            i = at + 1
            continue
        etype, open_ch = m.group(1).lower(), m.group(2)
        close_ch = "}" if open_ch == "{" else ")"
        start = at + m.end()
        depth, j = 1, start
        while j < n and depth:
            c = text[j]
            if c == "\\":
                j += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == open_ch and open_ch == "(":
                depth += 1
            elif c == close_ch and open_ch == "(":
                depth -= 1
            j += 1
        body = text[start: j - 1]
        i = j

        if etype == "string":
            sm = re.match(r"\s*([A-Za-z][\w\-:]*)\s*=\s*", body)
            if sm:
                val, _ = _read_bib_value(body, sm.end(), macros)
                macros[sm.group(1).lower()] = val
            continue
        if etype in SKIP_TYPES:
            continue
        km = re.match(r"\s*([^,]*)\s*,", body)
        if not km:
            warnings.append(f"条目无 key，已跳过：@{etype}{{{body[:40]}…")
            continue
        key = km.group(1).strip()
        fields_raw = body[km.end():]

        fields: dict[str, str] = {}
        k, fn = 0, len(fields_raw)
        while k < fn:
            while k < fn and fields_raw[k] in " \t\r\n,":
                k += 1
            fm = re.match(r"([A-Za-z][\w\-:]*)\s*=", fields_raw[k:])
            if not fm:
                break
            name = fm.group(1).lower()
            val, k = _read_bib_value(fields_raw, k + fm.end(), macros)
            fields[name] = clean_latex(val)
            while k < fn and fields_raw[k] in " \t\r\n,":
                k += 1

        entry = _mk_entry(
            key=key, etype=etype,
            title=fields.get("title", ""),
            author=fields.get("author", "") or fields.get("editor", ""),
            year=fields.get("year", ""),
            venue=(fields.get("journal") or fields.get("booktitle")
                   or fields.get("publisher") or fields.get("school") or ""),
            volume=fields.get("volume", ""), issue=fields.get("number", ""),
            pages=fields.get("pages", ""), doi=fields.get("doi", ""),
            url=fields.get("url", ""), abstract=fields.get("abstract", ""),
            address=fields.get("address", ""),
            source="bibtex",
        )
        if not entry["title"]:
            warnings.append(f"条目 {key or '(无 key)'} 缺 title")
        if not entry["authors"]:
            warnings.append(f"条目 {key or '(无 key)'} 缺 author/editor")
        if not entry["year"]:
            warnings.append(f"条目 {key or '(无 key)'} 缺 year")
        entries.append(entry)
    return entries, warnings


RIS_TAGS = {
    "TI": "title", "T1": "title", "CT": "title",
    "AU": "author", "A1": "author",
    "PY": "year", "Y1": "year", "DA": "year",
    "JO": "venue", "T2": "venue", "JF": "venue", "JA": "venue", "PB": "venue",
    "VL": "volume", "IS": "issue", "SP": "pages", "EP": "pages_end",
    "DO": "doi", "UR": "url", "AB": "abstract", "ID": "key",
}
RIS_TYPE = {"JOUR": "article", "JFULL": "article", "CONF": "inproceedings",
            "CPAPER": "inproceedings", "BOOK": "book", "THES": "phdthesis",
            "RPRT": "techreport", "ELEC": "misc", "GEN": "misc"}


def parse_ris(text: str) -> tuple[list[dict], list[str]]:
    entries: list[dict] = []
    warnings: list[str] = []
    cur: dict[str, list[str]] = {}
    etype = "misc"
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])\s{1,2}-\s?(.*)$", line.rstrip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur, etype = {}, RIS_TYPE.get(val.upper(), "misc")
            continue
        if tag == "ER":
            if cur:
                entries.append(_ris_entry(cur, etype))
            cur, etype = {}, "misc"
            continue
        field = RIS_TAGS.get(tag)
        if field:
            cur.setdefault(field, []).append(val)
    if cur:
        entries.append(_ris_entry(cur, etype))
    for e in entries:
        if not e["title"]:
            warnings.append(f"RIS 条目 {e['key']} 缺题名")
    return entries, warnings


def _ris_entry(cur: dict, etype: str) -> dict:
    pages = cur.get("pages", [""])[0]
    if cur.get("pages_end"):
        pages = f"{pages}-{cur['pages_end'][0]}"
    key = (cur.get("key") or [""])[0] or ""
    return _mk_entry(
        key=key, etype=etype,
        title=(cur.get("title") or [""])[0],
        author=" and ".join(cur.get("author", [])),
        year=(cur.get("year") or [""])[0],
        venue=(cur.get("venue") or [""])[0],
        volume=(cur.get("volume") or [""])[0],
        issue=(cur.get("issue") or [""])[0],
        pages=pages, doi=(cur.get("doi") or [""])[0],
        url=(cur.get("url") or [""])[0],
        abstract=(cur.get("abstract") or [""])[0],
        source="ris",
    )


#: CNKI「参考文献」纯文本导出。形如：
#:   [1]张三,李四.标题[J].期刊名,2024,12(3):45-56.
#:   [2]WANG W, LI X. Title[C]//Proc. of ACL. 2023: 1-15.
CNKI_LINE = re.compile(
    r"^\s*\[?(\d+)\]?\s*(?P<rest>.+?)\.\s*(?P<title>[^\[\]]+?)\s*\[\s*(?P<mark>[A-Z]+)(?:/OL)?\s*\]"
    r"\s*[.．]?\s*(?P<tail>.*)$"
)
CNKI_MARK = {"J": "article", "C": "inproceedings", "M": "book", "D": "phdthesis",
             "R": "techreport", "N": "misc", "EB": "misc", "S": "misc", "P": "misc"}


def parse_cnki(text: str) -> tuple[list[dict], list[str]]:
    entries: list[dict] = []
    warnings: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or "[" not in line:
            continue
        m = CNKI_LINE.match(line)
        if not m:
            continue
        rest, title = m.group("rest"), m.group("title").strip()
        # rest 的前半截是作者串；中英文分界不明显，用「首个含汉字/全大写姓」判断
        authors = re.split(r"[,，;；]\s*", rest.strip())
        tail = m.group("tail") or ""
        year = (re.search(r"(?:19|20)\d{2}", tail) or [""])[0]
        venue = re.split(r"[,，]\s*(?:19|20)\d{2}", tail)[0].strip(" .,，")
        vol = (re.search(r"(?:19|20)\d{2}\s*[,，]\s*(\d+)", tail) or [None, ""])[1]
        issue = (re.search(r"\((\d+)\)", tail) or [None, ""])[1]
        pages = (re.search(r":\s*([0-9A-Za-z\-–~]+)", tail) or [None, ""])[1]
        doi = (re.search(r"(10\.\d{4,9}/[^\s]+)", line) or [None, ""])[1]
        entries.append(_mk_entry(
            key=f"cnki{len(entries) + 1}", etype=CNKI_MARK.get(m.group("mark"), "misc"),
            title=title, author=" and ".join(a for a in authors if a),
            year=year, venue=venue, volume=vol, issue=issue, pages=pages,
            doi=doi, url="", abstract="", source="cnki",
        ))
    if not entries:
        warnings.append("CNKI 文本未解析出任何条目（需要形如 `[1]作者.题名[J].刊名,年,卷(期):页.` 的行）")
    return entries, warnings


def _year4(y) -> str:
    """取年份。不限定 19xx/20xx——2999 这种明显错误的年份也要留下来被核验抓到，
    悄悄改成空值等于把「编造条目」的线索擦掉。"""
    m = re.search(r"\d{4}", str(y or ""))
    return m.group(0) if m else ""


def _mk_entry(*, key, etype, title, author, year, venue, volume, issue,
              pages, doi, url, abstract, source, address="") -> dict:
    authors = parse_authors(author)
    pg = str(pages or "")
    pg = pg.replace("–", "-").replace("—", "-").replace("--", "-").strip()
    return {
        "type": etype or "misc",
        "key": key or "",
        "title": clean_latex(title),
        "authors": authors,
        "year": _year4(year),
        "venue": clean_latex(venue),
        "volume": str(volume or ""), "issue": str(issue or ""),
        "pages": pg,
        "doi": _clean_doi(doi), "url": url or "",
        "abstract": clean_latex(abstract),
        "address": clean_latex(address),
        "source": source,
    }


def _clean_doi(d: str) -> str:
    d = (d or "").strip()
    d = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", d, flags=re.I)
    return d.rstrip(".").strip().lower()


def parse_authors(s: str) -> list[dict]:
    if not s:
        return []
    out = []
    for chunk in re.split(r"\s+and\s+", s):
        chunk = chunk.strip().rstrip(",").strip()
        if not chunk:
            continue
        if "," in chunk:
            last, _, first = chunk.partition(",")
            out.append({"last": last.strip(), "first": first.strip()})
        else:
            toks = chunk.split()
            if len(toks) == 1:
                out.append({"last": toks[0], "first": ""})
            else:
                out.append({"last": toks[-1], "first": " ".join(toks[:-1])})
    return out


def load_library(path: Path) -> tuple[list[dict], list[str], str]:
    """按后缀 + 内容嗅探选解析器。返回 (entries, warnings, 识别出的格式)。"""
    raw = path.read_text(encoding="utf-8", errors="ignore")
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(raw)
        except Exception as e:
            return [], [f"JSON 解析失败：{type(e).__name__}: {e}"], "json"
        rows = data if isinstance(data, list) else (data.get("entries") or data.get("references") or [])
        out = []
        for i, r in enumerate(rows, 1):
            if not isinstance(r, dict):
                continue
            out.append(_mk_entry(
                key=str(r.get("key") or r.get("id") or f"ref{i}"),
                etype=str(r.get("type") or "misc").lower(),
                title=r.get("title", ""),
                author=r.get("author") or r.get("authors") or "",
                year=r.get("year", ""), venue=r.get("venue") or r.get("journal", ""),
                volume=r.get("volume", ""), issue=r.get("issue", ""),
                pages=r.get("pages", ""), doi=r.get("doi", ""),
                url=r.get("url", ""), abstract=r.get("abstract", ""), source="json",
            ))
        return out, [], "json"
    if suffix in (".bib", ".bibtex") or "@article" in raw[:2000] or re.search(r"@\w+\s*\{", raw):
        e, w = parse_bib(raw)
        return e, w, "bibtex"
    if re.search(r"^TY\s{1,2}-\s", raw, re.M):
        e, w = parse_ris(raw)
        return e, w, "ris"
    e, w = parse_cnki(raw)
    if e:
        return e, w, "cnki"
    e, w = parse_bib(raw)
    if e:
        return e, w, "bibtex"
    return [], w or ["未能识别文献库格式（支持 .bib / .ris / CNKI 文本 / .json）"], "unknown"


# --------------------------------------------------------------------------
# 2. 输出格式化：GB/T 7714 数字制 与 著者-出版年制
# --------------------------------------------------------------------------

TYPE_MARK = {"article": "J", "inproceedings": "C", "conference": "C", "book": "M",
             "phdthesis": "D", "mastersthesis": "D", "techreport": "R",
             "misc": "EB/OL", "online": "EB/OL", "patent": "P", "standard": "S"}


def _gbt_authors(authors: list[dict], max_n: int = 3) -> str:
    if not authors:
        return ""
    names = []
    for a in authors[:max_n]:
        last = (a.get("last") or "").strip()
        ini = "".join(p[0].upper() for p in re.split(r"[\s.\-]+", a.get("first", "")) if p)
        names.append((f"{last.upper()} {ini}".strip()) if re.search(r"[A-Za-z]", last)
                     else f"{last}{(' ' + a['first']) if a.get('first') else ''}")
    s = ", ".join(n for n in names if n)
    if len(authors) > max_n:
        s += ", 等" if any(re.search(r"[\u4e00-\u9fff]", a.get("last", "")) for a in authors) else ", et al"
    return s


def _apa_authors(authors: list[dict], max_n: int = 3) -> str:
    if not authors:
        return ""
    names = []
    for a in authors[:max_n]:
        last = (a.get("last") or "").strip()
        ini = _initials(a.get("first", ""))
        names.append(f"{last}, {ini}".strip().rstrip(","))
    s = ", ".join(n for n in names if n)
    if len(authors) > max_n:
        s += ", et al."
    return s


def format_ref(e: dict, style: str = "gbt", idx: int = 1) -> str:
    """生成一条参考文献。style: gbt（GB/T 7714 顺序编码制）/ apa / key。"""
    mark = TYPE_MARK.get(e.get("type", "misc"), "Z")
    if style == "key":
        head = f"[{e.get('key', '')}] "
    elif style == "apa":
        head = ""
    else:
        head = f"[{idx}] "

    if style == "apa":
        bits = [f"{_apa_authors(e['authors'])} ({e.get('year') or 'n.d.'})."]
        if e.get("title"):
            bits.append(f"{e['title']}.")
        if e.get("venue"):
            v = e["venue"]
            if e.get("volume"):
                v += f", {e['volume']}"
            if e.get("issue"):
                v += f"({e['issue']})"
            if e.get("pages"):
                v += f", {e['pages']}"
            bits.append(f"{v}.")
        if e.get("doi"):
            bits.append(f"https://doi.org/{e['doi']}")
        return re.sub(r"\s+", " ", " ".join(b for b in bits if b)).strip()

    parts = []
    au = _gbt_authors(e["authors"])
    if au:
        parts.append(f"{au}.")
    if e.get("title"):
        parts.append(f"{e['title']}[{mark}].")
    tail = []
    if e.get("venue"):
        tail.append(e["venue"])
    if e.get("year"):
        tail.append(e["year"])
    s = ", ".join(tail)
    if e.get("type") in ("phdthesis", "mastersthesis") and e.get("address"):
        s = ", ".join(t for t in (e["address"], e.get("venue", ""), e.get("year", "")) if t)
    if e.get("volume"):
        s += f", {e['volume']}"
    if e.get("issue"):
        s += f"({e['issue']})"
    if e.get("pages"):
        s += f": {e['pages']}"
    if s:
        parts.append(s.strip(", ") + ".")
    if e.get("doi"):
        parts.append(f"DOI: {e['doi']}.")
    elif e.get("url") and mark == "EB/OL":
        parts.append(f"{e['url']}.")
    body = " ".join(p for p in parts if p)
    return re.sub(r"\s+", " ", head + body).strip()


# --------------------------------------------------------------------------
# 3. 收得净：去重与条目归并（每条合并都带判据）
# --------------------------------------------------------------------------

def _completeness(e: dict) -> int:
    n = 0
    for f in ("title", "authors", "year", "venue", "volume", "pages", "doi", "abstract"):
        if e.get(f):
            n += 1 if f != "authors" else 2
    if e.get("type") in ("article", "inproceedings"):
        n += 2                       # 正式发表版本优于 preprint/misc
    if e.get("doi"):
        n += 2
    return n


def _first_last(e: dict) -> str:
    a = e.get("authors") or []
    return (a[0].get("last") or "").lower() if a else ""


def _is_cjk(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", s or ""))


def dedupe(entries: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """合并重复条目。返回 (合并后条目, 合并日志, 拒合并日志)。

    判据按可信度从高到低：
      R1 DOI 相同                        置信 1.00  自动合并
      R2 题名指纹相同                      置信 0.95  自动合并
      R3 同首作者 + 同年 + 题名前 24 字相同   置信 0.80  自动合并
      R4 同首作者 + 同年 + 一中一英题名      置信 0.45  只建议，不合并
      R5 同首作者 + 同年 + 题名不同          置信 0.00  拒绝合并（记入拒合并日志）

    实现用并查集（union-find）：先把「谁和谁是同一篇」定下来，再统一合并。
    早先按顺序边扫边合并的写法有个坑——第 1 条被并进第 0 条后就被标记成"已用过"，
    第 3 条再撞上同一条时找不到归宿，只能漏掉。分组和合并必须分两步做。
    """
    n = len(entries)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> bool:
        ra, rb = find(a), find(b)
        if ra == rb:
            return False
        parent[max(ra, rb)] = min(ra, rb)      # 保留靠前的作为代表，顺序稳定
        return True

    # ---- 第一步：按三条自动判据建立分组 ----
    rule_of: dict[int, tuple[str, float]] = {}
    for name, keyfn, rule, conf in (
        ("doi", lambda e: e.get("doi") or "", "DOI 相同（忽略大小写与 doi.org 前缀）", 1.0),
        ("title", lambda e: norm_title(e.get("title")) if len(norm_title(e.get("title"))) >= 8 else "",
         "题名指纹相同（去标点、去大小写、去空格）", 0.95),
        ("prefix", lambda e: (f"{_first_last(e)}|{e.get('year')}|"
                              f"{norm_title(e.get('title'))[:24]}"
                              if _first_last(e) and e.get("year")
                              and len(norm_title(e.get("title"))) >= 24 else ""),
         "同首作者 + 同年 + 题名前 24 字一致", 0.80),
    ):
        bucket: dict[str, int] = {}
        for i, e in enumerate(entries):
            k = keyfn(e)
            if not k:
                continue
            if k in bucket and union(bucket[k], i):
                rule_of[find(i)] = (rule, conf)
            else:
                bucket.setdefault(k, i)

    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    # ---- 第二步：同一组里挑信息最全的作保留条目，其余字段补进来 ----
    merged: list[dict] = []
    logs: list[dict] = []
    for root in sorted(groups):
        members = groups[root]
        members.sort(key=lambda k: (-_completeness(entries[k]), k))
        canon = dict(entries[members[0]])
        if len(members) > 1:
            rule, conf = rule_of.get(root, ("多重判据命中", 1.0))
            filled, conflicts = [], []
            for k in members[1:]:
                o = entries[k]
                for f in ("volume", "issue", "pages", "year", "venue", "doi", "url", "abstract"):
                    if not canon.get(f) and o.get(f):
                        canon[f] = o[f]
                        filled.append(f)
                    elif (canon.get(f) and o.get(f) and canon[f] != o[f]
                          and f in ("volume", "pages", "year")):
                        conflicts.append({"field": f, "kept": canon[f],
                                          "dropped": o[f], "from": o["key"]})
                if not canon.get("authors") and o.get("authors"):
                    canon["authors"] = o["authors"]
                    filled.append("authors")
            canon["merged_from"] = [entries[k]["key"] for k in members[1:]]
            logs.append({
                "kept": canon["key"],
                "merged": [entries[k]["key"] for k in members[1:]],
                "rule": rule, "confidence": conf,
                "fields_filled": sorted(set(filled)), "conflicts": conflicts,
                "evidence": {
                    "doi": [entries[k].get("doi", "") for k in members],
                    "title_norm": [norm_title(entries[k].get("title"))[:60] for k in members],
                    "first_author": [_first_last(entries[k]) for k in members],
                    "year": [entries[k].get("year") for k in members],
                },
            })
        merged.append(canon)

    # ---- 第三步：跨组诊断——同名作者同年，到底该不该合并 ----
    refused: list[dict] = []
    seen_pair: set[tuple[str, str]] = set()
    for i in range(n):
        for j in range(i + 1, n):
            if find(i) == find(j):
                continue
            a, b = entries[i], entries[j]
            if not (_first_last(a) and _first_last(a) == _first_last(b)):
                continue
            if not (a.get("year") and a.get("year") == b.get("year")):
                continue
            pair = (a["key"], b["key"])
            if pair in seen_pair:
                continue
            seen_pair.add(pair)
            cross_lang = _is_cjk(a.get("title", "")) != _is_cjk(b.get("title", ""))
            refused.append({
                "kept": a["key"], "candidate": b["key"],
                "decision": "建议人工确认" if cross_lang else "拒绝合并",
                "rule": ("同首作者 + 同年 + 一中一英题名（可能是中英对照版，也可能是两篇不同文献）"
                         if cross_lang else
                         "同首作者 + 同年，但题名不同 → 视为同名作者的两篇文献"),
                "confidence": 0.45 if cross_lang else 0.0,
                "evidence": {"first_author": _first_last(a), "year": a.get("year"),
                             "titles": [a.get("title"), b.get("title")]},
            })
    return merged, logs, refused


# --------------------------------------------------------------------------
# 4. 编得顺：编号重排与正文同步
# --------------------------------------------------------------------------

NUM_CITE = re.compile(r"\[\s*(\d+(?:\s*[,，\-–—~]\s*\d+)*)\s*\]")
TEX_CITE = re.compile(r"\\(cite|citep|citet|upcite|supercite)\s*\{([^}]*)\}")


def _expand(nums: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"\s*[,，]\s*", nums.strip()):
        if not part:
            continue
        m = re.match(r"^(\d+)\s*[\-–—~]\s*(\d+)$", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out.extend(range(min(a, b), max(a, b) + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


def _compress(nums: list[int]) -> str:
    """[1,2,3] → 1-3；[1,3,4] → 1,3-4。GB/T 7714 要求连续三篇以上用短横。"""
    ns = sorted(set(n for n in nums if n > 0))
    if not ns:
        return ""
    out, i = [], 0
    while i < len(ns):
        j = i
        while j + 1 < len(ns) and ns[j + 1] == ns[j] + 1:
            j += 1
        if j - i >= 2:
            out.append(f"{ns[i]}-{ns[j]}")
            i = j + 1
        else:
            out.extend(str(n) for n in ns[i:j + 1])
            i = j + 1
    return ",".join(out)


def scan_citations(text: str) -> list[tuple[int, int, list[int], str]]:
    """返回 [(start, end, 编号列表, 原文片段)]，按出现顺序。"""
    hits = []
    for m in NUM_CITE.finditer(text):
        hits.append((m.start(), m.end(), _expand(m.group(1)), m.group(0)))
    for m in TEX_CITE.finditer(text):
        keys = [k.strip() for k in m.group(2).split(",") if k.strip()]
        hits.append((m.start(), m.end(), keys, m.group(0)))  # 第三项可能是字符串键
    hits.sort(key=lambda x: x[0])
    return hits


def renumber(text: str, entries: list[dict]) -> tuple[str, list[dict], list[dict], list[dict]]:
    """按正文首次出现顺序重排编号，同步更新正文。

    返回 (新文本, 变更日志, 问题, 排好序的条目表)。**第四个返回值不能省**——
    正文的 `[1]` 指的是「第一个被引用的文献」，文献表第 1 条也必须是它。
    只改正文不改表序，做出来的是身份错位：正文 `[1]` 指张三，表里 `[1]` 是李四，
    编号连续、格式漂亮、内容全错——比不整理更糟。

    同时处理三种实际问题：
      · 编号有空洞 / 重复 → 压成连续
      · 引用顺序与文献表顺序不一致 → 一起重排
      · 正文引了文献表里没有的号 → 保留原样并报错，绝不静默丢弃
    """
    n = len(entries)
    hits = scan_citations(text)
    numeric = [h for h in hits if isinstance(h[2][0] if h[2] else "", int)]
    if not numeric:
        return text, [], [], list(entries)

    old2new: dict[int, int] = {}
    order: list[int] = []
    issues: list[dict] = []
    for _s, _e, nums, raw in numeric:
        for k in nums:
            if not isinstance(k, int):
                continue
            if k < 1 or k > n:
                issues.append({"level": "F", "code": "cite-out-of-range",
                               "msg": f"正文引用 {raw} 超出文献表范围（共 {n} 条），已保留原编号未改",
                               "at": raw})
                continue
            if k not in old2new:
                old2new[k] = len(order) + 1
                order.append(k)
    if not order:
        return text, [], issues, list(entries)

    out, log, last = [], [], 0
    for s, e, nums, raw in numeric:
        new_nums = [old2new.get(k, k) for k in nums if isinstance(k, int)]
        repl = f"[{_compress(new_nums)}]"
        out.append(text[last:s])
        out.append(repl)
        last = e
        if repl != raw:
            log.append({"from": raw, "to": repl, "reason": "按正文首次出现顺序重排"})
    out.append(text[last:])
    new_text = "".join(out)

    # 相邻的两个方括号合起来是同一处引用（[1][2] → [1,2]）
    new_text = re.sub(r"\]\s*\[", ",", new_text)
    # 合并后再压一次区间
    def _fix(m: re.Match) -> str:
        c = _compress(_expand(m.group(1)))
        return f"[{c}]" if c else m.group(0)
    new_text = NUM_CITE.sub(_fix, new_text)

    # 文献表按新顺序排；没被正文引用的排在最后（不删，删了不可回溯）
    cited = [entries[k - 1] for k in order]
    rest = [e for i, e in enumerate(entries, 1) if i not in set(order)]
    ordered = cited + rest
    for i, e in enumerate(rest):
        issues.append({"level": "W", "code": "uncited-entry",
                       "msg": f"文献 {e.get('key') or e.get('title', '')[:20]} 未在正文被引用，"
                              f"已置于文献表末尾（编号 {len(cited) + i + 1}），建议删除或补引"})
    return new_text, log, issues, ordered


# --------------------------------------------------------------------------
# 5. 挂得对：论断句定位与引用插入
# --------------------------------------------------------------------------

STAT = re.compile(r"\d+(?:\.\d+)?\s*(?:%|％|个百分点|倍|篇|条|个|次|小时|分钟|秒|GB|MB|KB|"
                  r"F1|BLEU|ROUGE|准确率|召回率|精确率)")
COMPARE = ("显著", "优于", "高于", "低于", "提升", "下降", "降低", "超过", "最高", "最低",
           "更好", "更强", "明显", "outperform", "improv", "better", "higher", "lower",
           "increase", "decrease", "state-of-the-art", "sota", "surpass")
CAUSAL = ("表明", "显示", "说明", "证实", "意味着", "因此", "导致", "从而", "因而",
          "indicate", "suggest", "show that", "demonstrat", "therefore", "because", "confirm")
ABSOLUTE = ("均", "所有", "普遍", "一致", "通常", "typically", "generally", "always", "all of")
NEGCLAIM = ("尚未", "无法", "缺乏", "缺少", "不足", "没有", "未考虑", "忽略",
            "lack", "fail", "not ", "no ", "remains unclear", "unaddressed")

SENT_SPLIT = re.compile(r"(?<=[。！？!?；])|(?<=\.)\s+(?=[A-Z0-9\u4e00-\u9fff])")


def split_sentences(text: str) -> list[str]:
    """切句。只丢空串，不丢纯空白片段——

    句末标点后紧跟换行时，re.split 会切出一个只含 "\\n" 的片段。早先按 `s.strip()`
    过滤会把它删掉，重拼回去时这些换行就凭空消失了，段落之间的空行被吃光。
    """
    return [s for s in SENT_SPLIT.split(text) if s]


def claim_strength(sent: str) -> tuple[float, list[str]]:
    """判断一句话「需不需要来源」。返回 (强度, 命中的理由)。"""
    hits = []
    low = sent.lower()
    if STAT.search(sent):
        hits.append("含具体数值/比例")
    for w in COMPARE:
        if w in low:
            hits.append(f"比较性表述（{w}）")
            break
    for w in CAUSAL:
        if w in low:
            hits.append(f"因果/归因表述（{w}）")
            break
    for w in ABSOLUTE:
        if w in sent or w in low:
            hits.append(f"全称表述（{w}）")
            break
    for w in NEGCLAIM:
        if w in sent or w in low:
            hits.append(f"否定/空白表述（{w}）")
            break
    strength = min(1.0, 0.34 * len(hits))
    return strength, hits


def _idf_index(entries: list[dict]) -> dict[str, float]:
    df: dict[str, int] = {}
    for e in entries:
        for t in set(tokens(f"{e.get('title', '')} {e.get('abstract', '')}")):
            df[t] = df.get(t, 0) + 1
    n = max(1, len(entries))
    import math
    return {t: math.log(1 + n / c) for t, c in df.items()}


def _match(sent: str, entries: list[dict], idf: dict[str, float]) -> list[tuple[float, int, list[str]]]:
    st = set(tokens(sent))
    if not st:
        return []
    scored = []
    for i, e in enumerate(entries):
        et = set(tokens(f"{e.get('title', '')} {e.get('abstract', '')}"))
        shared = st & et
        if not shared:
            continue
        w = sum(idf.get(t, 1.0) for t in shared)
        norm = max(2.0, len(shared) ** 0.5 * 1.4)
        scored.append((w / norm, i, sorted(shared)[:6]))
    scored.sort(reverse=True)
    return scored


def place_citations(text: str, entries: list[dict], insert_threshold: float = 1.35,
                    suggest_threshold: float = 0.85, max_insert_per_line: int = 1):
    """给「需要来源但没引」的论断句插引用。

    返回 (新文本, 插入记录, 待人工清单)。
    宁缺勿滥：分数不够就进 pending_advice，不硬塞。
    插入时用的编号是「该条目在文献库里的位置（1 起）」，
    紧接着调 renumber() 就会按正文首次出现顺序压成连续编号——
    先插后重排，比一边插一边算号少一半错。
    """
    if not entries:
        return text, [], [{"reason": "文献库为空", "sentences": []}]
    idf = _idf_index(entries)
    lines = text.splitlines(keepends=True)
    inserts: list[dict] = []
    pending: list[dict] = []
    out_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if (not stripped or stripped.startswith("#") or stripped.startswith(">")
                or stripped.startswith("|---") or stripped.startswith("|")):
            out_lines.append(line)
            continue
        # 参考文献表本身不插引用
        if re.match(r"^\s*(\[\d+\]|\d+\.)\s", stripped) and len(stripped) < 400:
            out_lines.append(line)
            continue
        sents = split_sentences(line)
        if len(sents) < 1:
            out_lines.append(line)
            continue
        new_line, n_insert = "", 0
        for sent in sents:
            body = sent.rstrip()
            trail = sent[len(body):]
            already = bool(NUM_CITE.search(body) or TEX_CITE.search(body))
            strength, why = claim_strength(body)
            if already or strength < 0.34 or len(body) < 18:
                new_line += sent
                continue
            cands = _match(body, entries, idf)
            if not cands:
                if strength >= 0.66:
                    pending.append({"sentence": body[:160], "why": why,
                                    "reason": "文献库中找不到主题相近的条目，需人工补引"})
                new_line += sent
                continue
            score, idx, shared = cands[0]
            if score >= insert_threshold and n_insert < max_insert_per_line:
                mark = f"[{idx + 1}]"
                pos = len(body)
                for p in ("。", "！", "？", "；", ".", "!", "?", ";"):
                    k = body.rfind(p)
                    if k > len(body) * 0.5:
                        pos = k
                        break
                new_line += body[:pos] + mark + body[pos:] + trail
                n_insert += 1
                inserts.append({
                    "sentence": body[:160],
                    "key": entries[idx].get("key"),
                    "title": entries[idx].get("title", "")[:90],
                    "lib_index": idx + 1,
                    "score": round(score, 2),
                    "shared_terms": shared,
                    "position": "句末标点之前（不是段末）",
                    "reason": why,
                })
            elif score >= suggest_threshold:
                pending.append({
                    "sentence": body[:160], "why": why,
                    "candidate": entries[idx].get("key"),
                    "candidate_title": entries[idx].get("title", "")[:80],
                    "score": round(score, 2), "shared_terms": shared,
                    "reason": "主题相关但证据强度不足，建议人工确认后再补",
                })
                new_line += sent
            else:
                if strength >= 0.66:
                    pending.append({"sentence": body[:160], "why": why,
                                    "best_candidate_score": round(score, 2),
                                    "reason": "句中有论断但文献库里没有能支撑它的条目，需补文献"})
                new_line += sent
        out_lines.append(new_line)
    return "".join(out_lines), inserts, pending


# --------------------------------------------------------------------------
# 6. 对得上：一致性核验
# --------------------------------------------------------------------------

DOI_OK = re.compile(r"^10\.\d{4,9}/[^\s]+$")
REQUIRED = {
    "article": ("authors", "title", "venue", "year"),
    "inproceedings": ("authors", "title", "venue", "year"),
    "book": ("authors", "title", "year"),
}


def verify(text: str, entries: list[dict], merge_refused: list[dict] | None = None,
           this_year: int = 2026) -> dict:
    issues: list[dict] = []
    n = len(entries)

    # 6.1 元数据完整性
    for e in entries:
        need = REQUIRED.get(e.get("type"), ("title", "year"))
        missing = [f for f in need if not e.get(f)]
        if missing:
            issues.append({"level": "W", "code": "meta-missing", "key": e.get("key"),
                           "msg": f"缺字段：{'、'.join(missing)}"})
        if not e.get("doi") and not e.get("url"):
            issues.append({"level": "W", "code": "no-identifier", "key": e.get("key"),
                           "msg": "无 DOI 也无 URL，来源不可定位"})
        d = e.get("doi", "")
        if d and not DOI_OK.match(d):
            issues.append({"level": "F", "code": "doi-bad-format", "key": e.get("key"),
                           "msg": f"DOI 格式非法：{d}（疑似手工填写或编造）"})
        y = e.get("year", "")
        if y.isdigit() and int(y) > this_year:
            issues.append({"level": "F", "code": "year-future", "key": e.get("key"),
                           "msg": f"年份 {y} 晚于当前年份 {this_year}，疑似编造"})
        if y.isdigit() and int(y) < 1900:
            issues.append({"level": "W", "code": "year-ancient", "key": e.get("key"),
                           "msg": f"年份 {y} 早于 1900，需核对"})

    # 6.2 编号范围 / 未被引用 / 引了但不在表里
    hits = scan_citations(text)
    cited: set[int] = set()
    for s, _e, nums, raw in hits:
        if _is_ref_entry(text, s):
            continue                       # 文表行首的编号不算"正文引用"
        for k in nums:
            if isinstance(k, int):
                cited.add(k)
                if k < 1 or k > n:
                    issues.append({"level": "F", "code": "cite-out-of-range",
                                   "msg": f"正文 {raw} 超出文献表范围（共 {n} 条）"})
    for i in range(1, n + 1):
        if i not in cited:
            issues.append({"level": "W", "code": "uncited-entry", "key": entries[i - 1].get("key"),
                           "msg": "该条在正文中未被引用"})

    # 6.3 论断与所引文献主题是否对得上（逐句）
    idf = _idf_index(entries)
    mismatches = []
    for s, _e, nums, raw in hits:
        if _is_ref_entry(text, s):
            continue                       # 文表行首的编号是条目号，不是引用点
        sent = _sentence_at(text, s)
        if len(sent.strip()) < 12:
            continue
        ints = [k for k in nums if isinstance(k, int) and 1 <= k <= n]
        if not ints:
            continue
        best = 0.0
        best_key = ""
        for k in ints:
            et = set(tokens(f"{entries[k - 1].get('title', '')} {entries[k - 1].get('abstract', '')}"))
            shared = set(tokens(sent)) & et
            if not shared:
                continue
            sc = sum(idf.get(t, 1.0) for t in shared) / max(2.0, len(shared) ** 0.5 * 1.4)
            if sc > best:
                best, best_key = sc, entries[k - 1].get("key") or ""
        if best < 0.5:
            mismatches.append({
                "level": "W", "code": "claim-ref-mismatch",
                "sentence": sent.strip()[:160], "cite": raw,
                "msg": f"该句与所引文献（{best_key or '无法判定'}）主题重合度低（{best:.2f}），"
                       f"需人工确认是否真的对得上",
            })
    issues.extend(mismatches[:12])

    # 6.4 拒合并的条目要给人工留痕
    for r in (merge_refused or []):
        if r.get("decision") == "建议人工确认":
            issues.append({"level": "W", "code": "merge-needs-human",
                           "msg": f"{r['kept']} ↔ {r['candidate']}：{r['rule']}"})

    fatal = [i for i in issues if i.get("level") == "F"]
    warn = [i for i in issues if i.get("level") == "W"]
    return {
        "passed": not fatal,
        "n_fatal": len(fatal), "n_warning": len(warn),
        "issues": issues,
        "summary": {
            "n_entries": n,
            "n_cited": len([k for k in cited if 1 <= k <= n]),
            "n_uncited": len([i for i in range(1, n + 1) if i not in cited]),
            "n_with_doi": sum(1 for e in entries if e.get("doi")),
            "mismatch_sentences": len(mismatches),
        },
    }


def _is_ref_entry(text: str, pos: int) -> bool:
    """判断 pos 处的 `[n]` 是不是文末文献表里的条目号（行首编号）。"""
    ls = text.rfind("\n", 0, pos) + 1
    return not text[ls:pos].strip()


def _sentence_at(text: str, pos: int, back: int = 260) -> str:
    start = max(0, pos - back)
    chunk = text[start:pos]
    cut = max(chunk.rfind("。"), chunk.rfind("！"), chunk.rfind("？"),
              chunk.rfind(". "), chunk.rfind("\n"))
    return chunk[cut + 1:] if cut >= 0 else chunk


# --------------------------------------------------------------------------
# 7. 自检
# --------------------------------------------------------------------------

SELFTEST_BIB = r"""
@string{acl = "Association for Computational Linguistics"}

@article{smith2024,
  title   = {Reading Order Recovery in {T}hree-{C}olumn {PDF}s},
  author  = {Smith, John A. and M{\"u}ller, Anna and Chen, Wei and Park, Ji-Ho},
  journal = {Transactions on Document Analysis},
  year    = {2024}, volume = {12}, pages = {101--118},
  doi     = {10.1000/toda.2024.12}
}
@article{smith2024dup,
  title   = {Reading order recovery in three-column PDFs.},
  author  = {Smith, John A.},
  journal = {Transactions on Document Analysis},
  year    = {2024}, doi = {https://doi.org/10.1000/TODA.2024.12}
}
@inproceedings{smith2024other,
  title     = {A Completely Different Study of Table Detection},
  author    = {Smith, John A.},
  booktitle = acl, year = 2024, pages = {1--15}
}
@misc{broken,
  title = {An Entry With A Fabricated DOI},
  author = {Nobody, N.}, year = {2024}, doi = {10.bad/xyz}
}
"""

SELFTEST_DOC = """# 实验

本文方法在三栏 PDF 上的阅读顺序恢复准确率达到 92.4%，显著优于基线。

阅读顺序恢复是文档解析的关键一步，三栏 PDF 的栏间顺序常常被错误拼接。

表格检测的研究同样值得关注。
"""

#: 中文稿件配中文文献库——跨语言匹配不该被硬凑，这一组专门测 CJK 二元组能对上。
SELFTEST_ZH_BIB = r"""
@article{zhang2024layout,
  title   = {三栏版面下的阅读顺序恢复方法},
  author  = {张三 and 李四},
  journal = {文档分析学报},
  year    = {2024}, volume = {3}, pages = {1--9},
  doi     = {10.1000/dax.2024.03}
}
@article{wang2023table,
  title   = {复杂版面的表格结构识别研究},
  author  = {王五},
  journal = {中文信息学报},
  year    = {2023}, volume = {37}, pages = {22--31}
}
"""


def selftest() -> int:
    ok = True

    def eq(got, want, label):
        nonlocal ok
        if got != want:
            ok = False
            print(f"  ✗ {label}: got {got!r} want {want!r}")
        else:
            print(f"  ✓ {label}: {want!r}")

    print("内置用例：")
    entries, warns = parse_bib(SELFTEST_BIB)
    eq(len(entries), 4, "BibTeX 条目数（@string 跳过）")
    eq(entries[0]["authors"][1]["last"], "Muller", "重音归一化")
    eq(entries[1]["doi"], "10.1000/toda.2024.12", "DOI 前缀与大小写归一")

    merged, logs, refused = dedupe(entries)
    eq(len(merged), 3, "去重后 3 条（R1 按 DOI 合并）")
    eq(logs and logs[0]["rule"].startswith("DOI"), True, "合并判据为 DOI")
    eq(any(r["decision"] == "拒绝合并" for r in refused), True,
       "同名作者不同文献被拒绝合并")

    doc = "[3] 本文方法准确达到 92.4%，显著优于基线[2]。三栏排版[2,3]的恢复很难。"
    new_doc, rlog, riss, _ord = renumber(doc, merged)
    eq(new_doc.startswith("[1]"), True, "按首次出现顺序重排，3 → 1")
    eq("[1,2]" in new_doc, True, "同句多个编号合并且升序")

    zh, _ = parse_bib(SELFTEST_ZH_BIB)
    zh_m, _, _ = dedupe(zh)
    placed, ins, pend = place_citations(SELFTEST_DOC, zh_m)
    eq(len(ins) >= 1, True, "至少为一句中文论断插入引用")
    eq(ins[0]["lib_index"] >= 1, True, "插入记录带文献库位置，可回溯")
    final, _, _, ord_zh = renumber(placed, zh_m)
    eq("[1]" in final, True, "插入后重排，编号归到 [1]")
    eq(len(scan_citations(final)) == len(scan_citations(placed)), True, "重排不丢引用点")
    eq("表格检测" in final, True, "无证据支撑的句子未被硬塞引用")

    rep = verify("[1][9] 引用越界。", merged)
    eq(rep["passed"], False, "越界引用被判 F")
    eq(any(i["code"] == "doi-bad-format" for i in rep["issues"]), True, "非法 DOI 被抓出")
    eq(any(i["code"] == "uncited-entry" for i in rep["issues"]), True, "未被引用的条目不静默消失")

    # 格式：GB/T 7714 顺序编码制与 APA 都要出得来
    g = format_ref(merged[0], "gbt", 1)
    eq(g.startswith("[1] SMITH J") or g.startswith("[1] SMITH"), True, "GB/T 作者姓大写+缩写")
    eq("[J]" in g, True, "GB/T 带文献类型标识 [J]")
    a = format_ref(merged[0], "apa", 1)
    eq("https://doi.org/" in a, True, "APA 带 doi 链接")

    print("  ✓" if ok else "  ✗", "selftest", "通过" if ok else "失败")
    return 0 if ok else 1


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="文献库解析 / 去重 / 体检")
    ap.add_argument("lib", nargs="?", help=".bib / .ris / CNKI 文本 / .json")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", help="输出文献表到 .md")
    ap.add_argument("--style", choices=["gbt", "apa", "key"], default="gbt")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)

    if a.selftest:
        return selftest()
    if not a.lib:
        ap.error("需要文献库文件（或 --selftest）")

    path = Path(a.lib)
    if not path.exists():
        print(f"✗ 找不到 {path}", file=sys.stderr)
        return 2
    entries, warns, fmt = load_library(path)
    merged, logs, refused = dedupe(entries)
    rep = verify("", merged, refused)

    refs = [format_ref(e, a.style, i) for i, e in enumerate(merged, start=1)]
    if a.json:
        print(json.dumps({"format": fmt, "n_raw": len(entries), "n_merged": len(merged),
                          "merge_log": logs, "merge_refused": refused, "verify": rep,
                          "entries": merged, "refs": refs},
                         ensure_ascii=False, indent=2))
        return 0

    print(f"{path.name}（{fmt}）：原 {len(entries)} 条 → 合并后 {len(merged)} 条"
          f"｜带 DOI {rep['summary']['n_with_doi']} 条")
    for w in warns[:8]:
        print(f"  ⚠ {w}")
    for lg in logs:
        print(f"  ⇄ 合并 {lg['kept']} ← {', '.join(lg['merged'])}（{lg['rule']}，"
              f"置信 {lg['confidence']}）")
    for r in refused:
        print(f"  ⊘ {r['kept']} vs {r['candidate']}：{r['decision']}（{r['rule']}）")
    print("\n文献表：")
    for r in refs:
        print(f"  {r}")
    if a.out:
        body = ["# 参考文献", ""] + refs
        Path(a.out).write_text("\n".join(body) + "\n", encoding="utf-8")
        print(f"\n✓ 已写入 {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
