---
name: cite-manage
description: 参考文献与引用管理。给稿件做引用插入定位、编号连锁重排、文献去重归并、格式转换（GB/T 7714—2015 / APA）与来源核验（DOI、元数据、论断与文献是否对得上），输出可继续编辑的稿件、同步的文献表和逐条可回溯的变更记录。适用于论文改写、投稿前自查、Zotero/CNKI/RIS/BibTeX 文献库整理。
---

# cite-manage · 参考文献与引用管理

## 一句话

把「一堆稿件 + 一堆文献库」变成「一份引用挂得对、编号编得顺、条目收得净、来源对得上的成品」，
并且每一步改动都能逐条回溯，拿不准的明确标出来交给人。

## 什么时候用它

- 投稿前自查：正文引了但文表里没有、文表里有但正文没引、编号有空洞、中英文混排格式乱。
- 返修重排：插入/删除/调序之后，正文标记和文末列表要一起动。
- 文献库清洗：同一篇文献以预印本、正式版、中英文题名、不同数据库导出等多份存在。
- 引用定位：某些论断句明显需要来源，但作者忘了挂。

**不适用**：需要真正联网查 DOI 归属（本 Skill 只做格式与内部一致性核验，不做在线反查）；
需要生成 BibTeX 供 LaTeX 编译（本 Skill 输出成品文献表，不改 `.bib` 源文件）。

## 平台评测怎么调用（题面 Runtime contract 原文路径）

题面写明：评测把 Skill 装到 `/skills/weekly-skill`，用官方 Harness 跑每个固定案例，
运行时输入是 `/input/case.json` 与 `task.md`，工作目录 `/app/work`，
**最终结果和可编辑产物放 `/app/output`，其中必须有 `result.json`，
且带齐 `output_contract` 的全部字段和 `case_id`。**

一条命令即可：

```bash
python /skills/weekly-skill/scripts/run_case.py
```

零参数运行时的行为：

1. 依次探测 `/input` → `/app/input` → `/app/work` → `/app/data` → `/workspace` → `/mnt/data` → 当前目录，找 `case.json` 与稿件/文献库；
2. 优先写 `/app/output`；父目录不可写时降级到 `/app/outputs` → `/workspace/outputs`；
3. 产出 `result.json` + `manuscript_cited.md` + `references.md` + `.work/merge_log.json`。

也可以显式指定（本地调试用）：

```bash
python scripts/run_case.py --input <案例目录> --out <输出目录> --work <工作目录>
```

`result.json` 的字段：

| 字段 | 内容 |
| --- | --- |
| `case_id` / `status` | 原样带回的案例标识；`ok` / `partial` / `failed` |
| `manuscript_cited` | 成品稿件（Markdown 或纯文本），引用已插入并重排，文末是重建后的文献表 |
| `references` | 成品文献表，GB/T 7714—2015 顺序编码制 |
| `citations` | 本次插入的每一处：句子、命中条目、匹配分、共现词、插入位置 |
| `citation_mapping` | 编号改写记录（旧号 → 新号） |
| `merge_log` | 每条合并的判据、置信度、补全字段、字段冲突 |
| `merge_refused` | 拒绝合并 / 建议人工确认的条目对，附理由 |
| `verification` | 核验结果：F（致命）/ W（告警）分级，含逐句主题匹配 |
| `change_log` | 全部改动的统一流水（合并 / 插入 / 重排） |
| `pending_advice` | 有论断但找不到证据的句子——**不硬塞引用**，交人工 |
| `uncertainty` | 材料缺口、降级路径、未能自动填充的契约字段 |
| `evidence` | 输入文件名、文献库格式、条目数变化、引用点总数 |

## 四个动作怎么做的（也是四类问题的解法）

### 挂得对 · `citelib.place_citations()`

1. 按 `。！？；.` 切句，跳过标题行、表格行、文献表行；
2. 判「这句话需不需要来源」：含数值/比例、比较性表述（显著优于、提升）、因果归因（表明、显示）、
   全称表述（均、普遍、all）、否定或空白表述（尚未、缺乏）；
3. 用 TF-IDF 加权的中文二元组 + 英文词重合度，从文献库里找最能支撑它的条目；
4. 分数过线 → 插到**句末标点之前**（不是段末、不是图注旁）；分数不够 → 进 `pending_advice`。

**自我约束**：找不到证据时宁可不插。编造对应关系比漏引更贵。

### 编得顺 · `citelib.renumber()`

1. 按正文首次出现顺序重新编号，`[3] → [1]`、`[1] → [2]` 这类全部改写；
2. 同处多个编号合并升序，`[1][2]` → `[1,2]`；连续三篇以上压成区间 `[1-3]`；
3. 正文引了文献表里没有的编号 → **保留原样并报 F 级错误**，不静默删除；
4. 文献表按新顺序重排；没被引用的条目移到表末并告警（不删，删了不可回溯）。

关键设计：**旧文献表整段丢弃、用重排后的表替换**。
如果只在整篇文本上就地改号，表里会出现「`[1] 张三…` 排在第 4 行」这种自相矛盾的成品——
那正是本题要消灭的问题。

### 收得净 · `citelib.dedupe()`

| 判据 | 置信度 | 动作 |
| --- | --- | --- |
| R1 DOI 相同（忽略大小写、`doi.org` 前缀） | 1.00 | 自动合并 |
| R2 题名指纹相同（去标点、大小写、空格） | 0.95 | 自动合并 |
| R3 同首作者 + 同年 + 题名前 24 字一致 | 0.80 | 自动合并 |
| R4 同首作者 + 同年 + 一中一英题名 | 0.45 | **只建议，不合并** |
| R5 同首作者 + 同年 + 题名不同 | 0.00 | **拒绝合并**，记入 `merge_refused` |

合并时保留信息最全的记录（正式发表版优于 preprint，有 DOI 加权），
缺的字段从被并条目补齐，卷/期/页/年冲突写进 `conflicts` 留痕。
用并查集先分组再合并——早先边扫边并的写法会漏掉「第三条撞上同一条」的情况。

### 对得上 · `citelib.verify()`

- 元数据完整性：按文献类型查必备字段（`article` 要 venue/year，`book` 要 year…）；
- 标识可定位：既无 DOI 也无 URL → 告警；
- DOI 格式：`^10\.\d{4,9}/\S+$`，不匹配 → **F**（疑似手工填写或编造）；
- 年份异常：晚于当前年份 → **F**；早于 1900 → 告警；
- 编号范围：正文引用超出表长 → **F**；
- 未被引用 / 引了但不在表里 → 双向都查；
- 逐句主题匹配：把「引用该条的那句话」和条目题名/摘要做重合度比对，过低 → 告警并列出该句。

## 输入支持

| 稿件 | `.md` `.markdown` `.txt` `.tex` `.docx`（docx 直接读 `word/document.xml`，不依赖 python-docx） |
| --- | --- |
| 文献库 | `.bib` `.bibtex`（支持 `@string` 宏、`#` 拼接、嵌套花括号、LaTeX 重音） / `.ris` / CNKI 纯文本导出 / `.json` |
| 没有独立文献库 | 自动解析稿件末尾「参考文献」节的 `[n] …` 行反推，精度较低并在 `uncertainty` 里说明 |

## 硬规则（照做，别绕）

1. **不编造引用。** 没有证据支撑的论断进 `pending_advice`，不插占位编号。
2. **不猜目录。** 路径优先按题面走，探测失败再逐级降级，降级事实写进 `uncertainty`。
3. **不静默丢条目。** 越界引用、未引用条目、合并冲突都必须出现在 `verification` 或 `change_log` 里。
4. **不擅自改 `.tex` 的 `\bibitem`。** 只重排 `\cite` 里的 key 顺序，文献段交人工。
5. **脚本跑不通就回退分步调用**，别死磕自动化入口：

   ```bash
   python scripts/citelib.py refs.bib --json            # 只体检文献库
   python scripts/citelib.py refs.bib --out refs.md     # 只生成 GB/T 文献表
   python scripts/citelib.py --selftest                 # 19 项内置用例
   ```

6. **不交预制答案。** `tests/fixtures/` 只是自检用的小样本，不是任何固定案例的结果。

## 异常处理

| 情况 | 行为 |
| --- | --- |
| 找不到稿件 | `status=failed`，`uncertainty` 说明，不产生假成品 |
| 找不到文献库 | 退到稿件自带文献表；再失败则只做编号与格式核验，`status=partial` |
| 文献库格式不认识 | 依次尝试 bib → ris → cnki → json，全失败则报 `unknown` 并说明 |
| 条目缺字段 | 逐条告警，仍参与编号与输出（不因为缺 DOI 就丢掉） |
| `docx` 损坏 | 捕获异常，跳过该文件并在 `uncertainty` 留记录 |
| 同一文件被判成文献库/稿件 | 后缀优先（`.md/.docx/.tex` 一律当正文），避免稿件被当文献表吃掉 |

## 自检

```bash
python tests/test_cite.py      # 53 项
python scripts/citelib.py --selftest   # 19 项
```

两条都必须全绿再提交。

## 边界

- 不联网核 DOI 归属，只按格式与前缀判可疑；真要确认得查 Crossref。
- 中文二元组匹配对「同义不同词」（图表 / 表格）不敏感，这类只能进 `pending_advice`。
- 只处理顺序编码制与著者-出版年制两种引用形态；脚注制需另接。
- 稿件结构不做改写：不调章节顺序、不改句子措辞，只动引用标记与文献表。

## 维护

- `scripts/citelib.py` 纯标准库，无第三方依赖；`scripts/run_case.py` 只多用了 `zipfile`/`xml`。
- 判据阈值集中在 `place_citations(insert_threshold=1.35, suggest_threshold=0.85)`，
  换领域时只调这两个数，不要改打分公式。
- 新增文献类型：在 `TYPE_MARK` 与 `REQUIRED` 各加一行即可。
