# Knowledge-capture session with a teacher (知识采集访谈指南)

Goal for the session: capture **3–5 complete cases**, each linked to resources, guiding principles, philosophy and theory, plus the shared nodes they need.

## Before the session (10 min)
1. Open `builder/index.html` in Chrome, Edge or Safari (double-click it; no internet or install needed).
2. Click **载入示例** to show the teacher the sample graph and the **本体结构 Schema** view (2 minutes). Then click **导出 JSON** to keep a copy if you like, and **清空** to start clean.
   *Or keep the sample nodes such as 3-6岁指南 and delete only the sample cases.*
3. Bring, if you can: the principal's philosophy statements, the kindergarten's internal rules, and the list of rooms and equipment.

> **Safari:** works with a double-click too. Each export asks "允许“”上的下载吗？" — click **允许**.

> **"Apple无法验证…是否包含…恶意软件" when opening an exported `.json`:** see [Opening exported files on macOS](../README.md#opening-exported-files-on-macos).

> Data is autosaved in this browser on this computer. Use the **same browser on the same machine** for the whole session, and click **导出 JSON** at the end and every 30 minutes as a backup.

## Order of work
Enter stable things first, so cases can link to them instead of creating duplicates.

| Step | What | Time |
|---|---|---|
| 1 | **Philosophy** 办园理念: 3–6 statements, each with *do / don't* | 15 min |
| 2 | **Guiding principles** 指导原则: the documents you actually refer to, plus the clauses you use | 15 min |
| 3 | **Cases**, one at a time, with the questions below | 20–30 min each |
| 4 | Review: the left panel **待完善案例** should be empty, or have a reason for each gap | 10 min |
| 5 | **导出 JSON**, then name the file `kg-<date>-<teacher>.json` | 1 min |

## Questions per case (ask in this order; each maps to a field or link)

**Case itself → properties**
1. What is the case called? Which subtype and form fit it? → *name, subtype, case_format*
2. What question, interest or experience sparked it? → *origin*
3. What should children gain? → *purpose* \*
4. Which age group and development domains does it cover? → *age_group, domain*
5. What activities could we try? How could we organize them? What questions could children explore? Add ideas under each branch or create a new one. → *theme_network*
6. What did children discover? What would you change next time? → *summary_reflection*
7. What stage has the case reached (草稿, 试行, 结项 or 获奖)? → *maturity*

**Links (select the case, then use the "＋ 添加" buttons in the right panel)**
8. Which sessions actually took place, and in what order? → HAS_ACTIVITY
9. **Resources**: what room, equipment, materials, tools or people does it need? Which ones come from the community? Mark those resources **社区资源（园外）**. Is each one essential or optional? Could something replace it? → USES_RESOURCE
10. **Guiding principles**: which rule or guideline does this satisfy? Is any safety bottom line involved? → GOVERNED_BY
11. **Philosophy**: which of our principles does this show? How? → ALIGNS_WITH
12. **Theory**: why does it work? Which step is backed by what (a paper, a theory, another kindergarten, a colleague)? → SUPPORTED_BY (fill in *step* and *rationale*)
13. Is it a variant, follow-up or alternative to another case? Is it part of a bigger routine? → RELATED_TO / PART_OF

If a resource, principle or theory doesn't exist yet, choose **＋ 新建…** in the link dialog. It creates the node and the link in one go.

## Tips
- Use one node per real thing. Before creating, type in the filter box of the link dialog to check whether it already exists.
- Keep names short (≤ 15 characters). Put the detail in properties.
- Write a guideline as **one document node plus clause nodes**, and link cases to the clause.
- If you're not sure, still save it with maturity **草稿**, or theory credibility **低(待验证)**, and fix it later.
- After the session: run `python scripts/kg.py validate kg-<date>.json`, then `load` it into Postgres. See the README.
