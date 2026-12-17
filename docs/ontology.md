# Kindergarten KG — Ontology (what is a node, what is a property, what is a link)

> Source of truth: [`ontology/ontology.json`](../ontology/ontology.json). This page explains it in plain words.
> Change the JSON first, then run `python scripts/sync_builder.py` so the visual builder picks it up.

## 1. The three building blocks

| Term in this project | Plain meaning | Example | Neo4j term | Postgres |
|---|---|---|---|---|
| **Node class** (label, 节点类型) | A *kind* of thing | Case, Resource | Label `:Case` | `kg_node.label` |
| **Subtype** (子类型) | A category inside a class | Case → DailyCare | Extra label `:DailyCare` | `kg_node.subtype` |
| **Instance** (实例 / node) | One concrete thing we record | "午睡前的渐暗过渡" | A node | one row in `kg_node` |
| **Property** (属性) | A fact *about one* instance, which stays with it | purpose, outcome, location | Node property | `kg_node.props` (JSONB) |
| **Relationship** (关系) | A link between two instances | Case **USES_RESOURCE** Nap room | Relationship | one row in `kg_edge` |
| **Relationship property** | A fact about the *link* itself | *how* the room is used | Relationship property | `kg_edge.props` |

**Rule of thumb: property or node?**
- If the value is used only by this one instance, make it a **property**. Examples: a case's purpose, steps, outcome.
- If several instances share it, or you want to ask "who else uses this?", make it a **node** and link to it. Examples: a nap room, a national guideline, Vygotsky's theory.
- For now, *purpose* and *outcome* are **properties** of Case, as you suggested. Later you can turn common goals (e.g. the five domains of the 指南) into their own `Goal` nodes. That only needs a new label and a new relationship, with no table changes.

## 2. The six node classes

Legend: **\*** = required.

### 2.1 Case 案例 (orange)
What a teacher actually does in a care or education activity. Usually a best practice.

| Subtypes | |
|---|---|
| DailyCare 生活照料 | arrival, meals, nap, toileting, hand-washing, dressing, departure |
| LearningActivity 教学活动 | planned learning activity |
| Play 游戏活动 | corner/area play, role play, block play |
| Outdoor 户外活动 | outdoor sports, nature |
| HealthSafety 健康安全 | health check, drills, illness |
| Transition 过渡环节 | between activities, settling-in, entering primary school |
| HomeSchool 家园共育 | parent communication & activities |
| Festival 节日/主题活动 | festivals, themed events |

| Property | 中文 | Type | Notes |
|---|---|---|---|
| name\* | 案例名称 | text | |
| case_format | 案例形式 | choice | 主题活动 or 项目式学习, independent of subtype |
| summary | 简述 | long text | one or two sentences |
| purpose\* | 目的/目标 | long text | why we do it, what children gain |
| age_group | 适用年龄段 | multi-choice | 托班 / 小班 / 中班 / 大班 / 混龄 |
| domain | 发展领域 | multi-choice | 健康 / 语言 / 社会 / 科学 / 艺术 |
| steps | 实施步骤 | long text | one step per line |
| duration | 时长 | text | |
| group_size | 组织形式/人数 | text | whole class / group / individual |
| expected_outcome | 预期成效 | long text | |
| actual_outcome | 实际成效 | long text | observed evidence, numbers if possible |
| key_points | 关键要点/注意事项 | long text | |
| reflection | 反思与改进 | long text | |
| teacher | 提供教师 | text | |
| maturity | 成熟度 | choice | 草稿 → 试行 → 最佳实践 |
| tags | 标签 | tags | |

### 2.2 Resource 资源 (green)
What the kindergarten has.

Subtypes: **Space** 空间场地 (classroom, nap room, special-light room) · **Facility** 设施设备 (lights, sinks, projector) · **Material** 材料/教玩具 (toys, blocks, books) · **Tool** 工具 (timers, picture cards, songs used as tools) · **Digital** 数字资源 · **Human** 人力资源 (nurse, staff with special skills) · **Community** 社区资源 (park, library, fire station).

Properties: name\*, description, location, quantity, specs (e.g. "dimmable 2700K warm light"), age_suitability, safety_notes, availability, condition (良好 / 需维护 / 缺少), owner, tags.

### 2.3 Philosophy 办园理念 (purple)
Experience summarised by the principal. It guides what we do and how we do it.

Subtypes: **CoreValue** 核心价值 · **EducationView** 教育观/儿童观 · **PracticeRule** 实践准则 · **CurriculumView** 课程观.

Properties: name\*, statement\* (one-line principle), explanation, **do** (应该这样做), **dont** (不应该这样做), origin (who said it, when, the story behind it), priority, tags.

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

- **主题活动** — “了解蝴蝶” can include a field trip, raising caterpillars and watching a documentary.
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
(Case: 午睡前的“渐暗”过渡  purpose=帮助幼儿平稳入睡 … actual_outcome=入睡时间 30→15 分钟)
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
- **To Neo4j**: run `python scripts/kg.py cypher graph.json > graph.cypher` (or use the builder's 导出 Cypher button) and run the output in Neo4j Browser. Labels, relationship types and properties carry over 1:1.
