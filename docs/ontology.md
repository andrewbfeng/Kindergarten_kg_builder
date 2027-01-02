# Kindergarten KG — Ontology (what is a node, what is a property, what is a link)

> Source of truth: [`ontology/ontology.json`](../ontology/ontology.json). This page explains it in plain words.
> Change the JSON first, then run `python scripts/sync_builder.py` so the visual builder picks it up.

## 1. The three building blocks

| Term in this project | Plain meaning | Example | Neo4j term | Postgres |
|---|---|---|---|---|
| **Node class** (label, 节点类型) | A *kind* of thing | Case, Resource | Label `:Case` | `kg_node.label` |
| **Subtype** (子类型) | A category inside a class | Case → ChildGrowthTheme | Extra label `:ChildGrowthTheme` | `kg_node.subtype` |
| **Instance** (实例 / node) | One concrete thing we record | "午睡前的渐暗过渡" | A node | one row in `kg_node` |
| **Property** (属性) | A fact *about one* instance, which stays with it | purpose, origin, location | Node property | `kg_node.props` (JSONB) |
| **Relationship** (关系) | A link between two instances | Case **USES_RESOURCE** Nap room | Relationship | one row in `kg_edge` |
| **Relationship property** | A fact about the *link* itself | *how* the room is used | Relationship property | `kg_edge.props` |

**Rule of thumb: property or node?**
- If the value is used only by this one instance, make it a **property**. Examples: a case's origin, purpose and reflections.
- If several instances share it, or you want to ask "who else uses this?", make it a **node** and link to it. Examples: a nap room, a national guideline, Vygotsky's theory.
- A development goal is a reusable Philosophy node. Its domains are optional classifications. Link it to the school’s own vision independently.

## 2. The six node classes

Legend: **\*** = required.

### 2.1 Case 案例 (orange)
A case records what sparked an exploration, how the teacher planned it and what the children discovered.

| Subtype | 中文 |
|---|---|
| ChildGrowthTheme | 幼儿成长主题活动 |
| CubeSpaceInquiry | 魔方空间探究活动 |
| SeasonalFestival | 四季节气节庆活动 |
| InterestClub | 兴趣培育社团活动 |

Choose a subtype and a form independently. Each of the four subtypes can use either form.
Existing cases can keep their original subtype until a teacher selects a new one.
The builder labels these values 旧分类 and excludes them from the choices for new cases.
Older exports using 主题活动 are accepted and saved as 主题式活动.

| Property | 中文 | Type | Notes |
|---|---|---|---|
| name\* | 案例名称 | text | |
| case_format | 形式 | choice | 主题式活动 or 项目式学习, independent of subtype |
| origin | 案例缘起 | long text | the question, interest or event that started the case |
| purpose\* | 目的/目标 | long text | why we do it, what children gain |
| age_group | 适用年龄段 | multi-choice | 托班 / 小班 / 中班 / 大班 / 混龄 |
| domain | 发展领域 | multi-choice | 健康 / 语言 / 社会 / 科学 / 艺术 |
| theme_network | 主题网络 | mind map | suggested branches 主要活动, 活动形式 and 关键问题 |
| summary_reflection | 案例总结与反思 | long text | observations and what to change next time |
| teacher | 提供教师 | text | |
| maturity | 成熟度 | choice | 草稿 (default), 试行, 结项, 获奖 |

The case name is the root of the map. JSON and PostgreSQL store an ordered list of branches,
for example `[{"title":"关键问题","ideas":["怎样让搭好的建筑更稳？"]}]`. Teachers can save a
named branch with an empty list of ideas. The builder omits untouched suggestions.
Cypher exports encode the list as a JSON string because Neo4j properties cannot hold nested maps.

Editing an older case preserves retired fields in the data. The old maturity value 最佳实践
stays in place until the teacher selects another value. It does not imply an award.

### 2.2 Resource 资源 (green)
Resources available to the kindergarten, including those provided by community partners.

Subtypes: **Space** 空间场地 (classroom, nap room, special-light room) · **Facility** 设施设备 (lights, sinks, projector) · **Material** 材料/教玩具 (toys, blocks, books) · **Tool** 工具 (timers, picture cards, songs used as tools) · **Digital** 数字资源 · **Human** 人力资源 (nurse, staff with special skills).

Properties: name\*, **is_community** (boolean, default false), description, location, quantity, specs (e.g. "dimmable 2700K warm light"), age_suitability, safety_notes, availability, condition (良好 / 需维护 / 缺少), owner, tags.

Choose the subtype by what the resource is. Mark `is_community` true for outside resources (园外), false for in-school resources (园内). A school library and a public library are both **Space**. Only the latter has the checkbox selected.

Older records with subtype `Community` open with the box checked and the subtype left blank. Choose the appropriate subtype when editing. Other older resources default to 园内. IDs and relationships stay intact.

### 2.3 Philosophy 办园理念 (purple)
The kindergarten’s beliefs, development priorities and guidance for practice.

The four original subtypes are **CoreValue** 核心价值, **EducationView** 教育观/儿童观, **PracticeRule** 实践准则 and **CurriculumView** 课程观. Four additional subtypes describe child development and school aspirations.

以中班“花与昆虫”为例，每行可单独建一条办园理念。

| 子类型 | 怎么区分 | 理念名称 | 理念表述 |
| --- | --- | --- | --- |
| 儿童发展需要 `DevelopmentNeed` | 儿童需要什么机会或支持？ | 交往与参与 | 儿童需要与同伴交换发现、共同决策的机会。 |
| 儿童发展目标 `DevelopmentGoal` | 希望儿童逐渐能做到什么？ | 中班·同伴合作 | 能与同伴分工观察，交流发现，并共同调整判断。 |
| 关键经验 `KeyExperience` | 换个情境还能用什么方法？ | 对照不同来源的观察记录 | 比较自己与同伴的记录，可以发现差异并修正解释。 |
| 园本育人愿景 `EducationVision` | 园所希望儿童形成什么品质？ | 乐于合作 | 愿意倾听并与他人合作。 |

只有儿童发展目标可以选填 `domain`（健康、语言、社会、科学、艺术，可多选）。详见[课程关系示例、投稿与升级](curriculum.md)。

全园育人目标和分龄目标都选“儿童发展目标”，用名称、表述或内涵解读说明层次。活动中实际发生的观察、分工和交流仍记在活动节点。案例或资源通过 `ALIGNS_WITH` 指向相关理念，其他案例可复用同一条关键经验。关联只表示体现理念，不能据此判断目标达成。

Properties: name\*, statement\* (one-line principle), explanation, **do** (应该这样做), **dont** (不应该这样做), origin (who said it, when, the story behind it).

> The *do / don't* pair is what makes a philosophy usable to check a case against.

### 2.4 TheorySupport 理论支撑 (blue)
Evidence that justifies an activity.

Subtypes: **Theory** 经典理论 · **Paper** 论文/研究 · **Book** 书籍/文章 · **ExternalPractice** 外园经验 · **ExpertKnowledge** 同事/专家经验 · **WebSource** 网络资料.

Properties: name\*, author, key_points\*, citation, url, year, **credibility** (高 academic/official · 中 peer experience · 低 to verify), contributor, tags.

### 2.5 GuidingPrinciple 指导原则 (red)
Requirements from government or upper management. Mostly a bottom line.

Subtypes: **Law** 法律法规 · **NationalGuideline** 国家指南/规程 · **LocalPolicy** 地方政策 · **GroupRequirement** 集团/上级要求 · **InternalRule** 园内制度 · **Clause** 条款 (one clause of a document).

Properties: name\*, issuer, level (国家 / 省市 / 区县 / 集团 / 园所), doc_number, requirement\* (original text), **strength** (底线 must · 目标 should · 建议 may), check_method, effective_date, url, tags.

> Record a long document as one node, and each clause you actually use as a `Clause` node linked to it with `PART_OF`. Cases then link to the precise clause.

### 2.6 Activity 活动 (teal)

Each Activity records one session. Teachers enter a free-form category. Use separate nodes for repeated sessions, even if their categories match.

| Property | 中文 | Storage |
|---|---|---|
| name* | 活动名称 | text, required |
| category | 活动类目 | teacher-entered text |
| time, location | 时间、地点 | text, including date and time ranges |
| organization | 组织形式 | 个别 / 小组 / 集体 / 亲子 |
| question, content | 探究问题、活动内容 | long text |
| photos, videos, audio | 照片、录像、音频 | separate arrays of addresses |
| dialogue | 语言表征 | anonymized teacher–child dialogue |
| work_description, works | 作品表征 | description and an array of addresses for drawings, sculptures, etc. |

- **主题式活动** — “了解蝴蝶” can include a field trip, raising caterpillars and watching a documentary.
- **项目式学习** — “了解虹桥” can include two bridge-building sessions. Record each question, such as “为什么会塌？” and “怎样让桥更稳？”, on the corresponding Activity.

Store protected addresses such as `s3://archive/bridge.jpg` or `https://example.org/archive/bridge.jpg`, one per line. The builder stores the addresses as text and never uploads or fetches the files. Keep credentials, signed URLs and identifying details out of the graph. Addresses are included in graph exports and omitted from embedding text.

## 3. Relationships

| Relationship | 中文 | From → To | Relationship properties | Meaning |
|---|---|---|---|---|
| **HAS_ACTIVITY** | 包含活动 | Case → Activity | sequence (活动次序) | Optional, ordered numerically within the case |
| **USES_RESOURCE** | 使用资源 | Case → Resource | usage, necessity (必需/可选/可替代) | The case needs this resource (e.g. a room with special lights) |
| **GOVERNED_BY** | 遵循 | Case / Resource / Philosophy → GuidingPrinciple | how | Must comply with this bottom line |
| **ALIGNS_WITH** | 体现理念 | Case / Resource → Philosophy | how | Lies within the scope of the philosophy |
| **SUPPORTED_BY** | 理论支撑 | Case / Philosophy / Resource → TheorySupport | step, rationale | The theory justifies the case, or one *step* of it |
| **RESPONDS_TO** | 回应需要 | DevelopmentGoal → DevelopmentNeed | — | Which need does this goal address? |
| **SUPPORTS_GOAL** | 支撑目标 | KeyExperience → DevelopmentGoal | — | Which goal does this experience support? |
| **FULFILLS_VISION** | 落实愿景 | DevelopmentGoal → EducationVision | — | Which school aspiration does this goal put into practice? |
| **PART_OF** | 属于/子项 | X → X (same class, except Activity) | — | Hierarchy: clause→document, sub-belief→core value, nap case→daily routine |
| **RELATED_TO** | 相关 | Case → Case | relation (变式/前置/后续/替代) | Variants, follow-ups and alternatives |

```
                 ┌──────────── GOVERNED_BY ────────────┐
                 │                                     ▼
 Resource ◄─USES_RESOURCE── Case ──GOVERNED_BY──► GuidingPrinciple
                             │  │                     ▲
                ALIGNS_WITH  │  │ SUPPORTED_BY        │ GOVERNED_BY
                             ▼  ▼                     │
                     Philosophy ──SUPPORTED_BY──► TheorySupport
```

**Completeness rule:** every real Case should have at least one of each of
USES_RESOURCE, GOVERNED_BY, ALIGNS_WITH and SUPPORTED_BY. The builder marks gaps with a red dot, and
the `kg_case_gaps` SQL view lists them.

## 4. Worked example (in `data/sample_graph.json`)

```
(Case: 午睡前的“渐暗”过渡  purpose=帮助幼儿平稳入睡 … summary_reflection=试行两周，平均入睡时间由约30分钟降至约15分钟…)
   -[USES_RESOURCE {usage: 逐步调暗灯光, necessity: 必需}]-> (Resource/Space: 午睡室(可调光))
   -[USES_RESOURCE {necessity: 可选}]->                       (Resource/Digital: 轻音乐曲库)
   -[GOVERNED_BY {how: 保证午睡时长}]->                         (GuidingPrinciple: 幼儿园工作规程)
   -[GOVERNED_BY]->                                             (GuidingPrinciple/Clause: 健康领域·良好生活与卫生习惯)
   -[GOVERNED_BY {how: 关灯后教师留在午睡室}]->                   (GuidingPrinciple/InternalRule: 午睡巡视制度)
   -[ALIGNS_WITH {how: 入睡困难的孩子允许安静看书}]->               (Philosophy: 尊重每个孩子的节奏)
   -[SUPPORTED_BY {step: 步骤2-4 灯光渐暗}]->                     (TheorySupport/Paper: 光线与褪黑素分泌)
   -[PART_OF]->                                                 (Case: 一日生活环节)
```

> The guideline texts in the sample data are illustrative. Check them against the original documents before real use.

## 5. Extending later
- **New class** (e.g. `Goal`, `Child observation`, `Teacher`): add it under `labels` in the JSON, then add relationships that use it. No DDL change is needed.
- **New property**: add it to the class's `properties` list. Old nodes simply don't have it yet.
- **To Neo4j**: run `python scripts/kg.py cypher graph.json > graph.cypher` (or use the builder's 导出 Cypher button) and run the output in Neo4j Browser. See §2.1 for the JSON encoding of theme networks.
