# Kindergarten KG Builder · 幼儿园知识图谱

A knowledge graph of kindergarten practice: **cases**, their **activities**, the **resources** they use, the **guiding principles** that govern them,
the **philosophy** they embody, and the **theory** that supports them.
It is stored in **PostgreSQL + pgvector** today and modelled as a property graph, so it can move to **Neo4j** later without redesign.

![graph](docs/screenshot-graph.png)

## Teacher website (Tencent Cloud)
The authenticated [teacher website](docs/deploy-teachers.md) uses the shared PostgreSQL database.
Teachers have individual codes for a shared graph. The demo code opens a separate database with sample data. Keep children's personal information out of the graph.

[课程关系使用与升级](docs/curriculum.md) · 在办园理念中区分发展需要、发展目标、关键经验和园本育人愿景，按发展领域筛选目标。旧离线版需更新后才能读取新关系。

## School AI integration (MCP)
[Windows 与 macOS 快速接入](docs/mcp-clients.md) · Codex, Claude Code, VS Code Copilot and a [runnable Python agent example](scripts/kg_mcp_example.py).

[Connect a school AI client · 学校 AI 接入指南](docs/mcp.md) for read-only keyword search, node details and relationships.
Use Streamable HTTP over HTTPS or start the local stdio bridge. Both use the same cloud graph and a per-account Bearer token issued by the teacher website. Users can rotate or revoke their own token. Only the cloud service connects to PostgreSQL.

Before enabling any MCP queries, [migrate and approve AI sharing · 园内发布和 AI 共享](docs/ai-access.md). New and edited records stay internal until an administrator approves the reviewed version.

Optionally [enable teacher drafts and Builder review · 投稿与审核](docs/mcp-review.md). MCP can propose new nodes and links. Publication requires approval in Builder. See [capacity and recovery · 多人使用](docs/availability.md) for operating limits.

## Browser-only version (no install)
**Online:** https://andrewbfeng.github.io/Kindergarten_kg_builder/builder/ (always the latest `main`).
**Offline:** download `index.html` from the [latest release](https://github.com/andrewbfeng/Kindergarten_kg_builder/releases/latest) and open it in Chrome, Edge or Safari. It is one file.
(`start-builder.command` optionally serves it on `http://localhost` instead.)

Your data is saved in your own browser, separately for each address (online, offline file, localhost). Nothing is sent to a server. Use **导出 JSON** / **导入 JSON** to back it up or move it.
- **＋ 新建节点**: add a case, activity, resource, philosophy, theory or guiding principle, using forms generated from the ontology
- Choose the case subtype independently of its form (**主题式活动** or **项目式学习**). Under **活动**, use **＋ 添加** to link each session in order. Store only protected media addresses such as `s3://bucket/key`, one per line.
- Record what sparked the case in **案例缘起**. Use **主题网络** to brainstorm activities, formats and questions. Rename branches, add ideas or create a branch of your own. After the activities, fill in **案例总结与反思** and update **成熟度** (草稿 / 试行 / 结项 / 获奖).
- Choose a resource type first. Check **社区资源（园外）** for a resource provided by the community, such as a public library (**空间场地**) or a visiting firefighter (**人力资源**). Search for **园内** or **园外** to find resources by source.
- Select a case to see the four required link groups (资源 / 指导原则 / 理念 / 理论). Use **＋ 添加** to link to an existing node or create a new one
- Neo4j-style force graph: drag, zoom, click to highlight neighbours, search, and filter by type or relationship
- **本体结构 Schema** shows the ontology itself, for explaining the model
- Red dots and the **待完善案例** panel show cases missing a link
- Autosaves in the browser. **导出 JSON** (backup / load to DB), **导出 Cypher** (Neo4j), **导出图片**

See [docs/session_guide.md](docs/session_guide.md) for the interview script and [docs/ontology.md](docs/ontology.md) for every class, property and relationship.

## Opening exported files on macOS
Every file a browser downloads gets the macOS "downloaded from the internet" mark. Double-clicking such a file in **Finder** when the default app for `.json` is an
editor (e.g. Sublime Text) makes macOS show
"Apple无法验证“kg-….json”是否包含可能危害Mac安全或泄漏隐私的恶意软件" with only 移到废纸篓 / 完成.
The file is fine — it is plain text. Either:

- **Right-click → 打开方式 → Sublime Text** (a one-off "Open With" works; the warning appears when Sublime is the *default* app), or
- **Open it from inside the editor:** in Sublime Text use **File → Open…** (or drag the file onto the Sublime window), or
- **Remove the mark** once per batch of exports, in Terminal:
  ```bash
  xattr -d com.apple.quarantine ~/Downloads/kg-*.json
  ```

Loading a file back with **导入 JSON** or `python scripts/kg.py load` is not affected.

## Repository layout
```
ontology/ontology.json   single source of truth: labels, subtypes, properties, relationships
data/sample_graph.json   example graph (20 nodes / 24 edges)
builder/index.html       visual builder (ontology + sample embedded by scripts/sync_builder.py)
db/schema.sql            Postgres + pgvector schema (property graph, ontology-checked edges)
db/queries.sql           example queries with their Cypher equivalents
scripts/kg.py            validate / init / load / export / cypher / embed / search
scripts/sync_builder.py  re-embed ontology + sample into the builder after editing them
docs/                    ontology reference, session guide
```

## Database
```bash
docker compose up -d                       # Postgres 16 + pgvector on localhost:5432 (kg/kg)
pip install -r requirements.txt
python scripts/kg.py init                  # create tables, register ontology
python scripts/kg.py validate kg-export.json
python scripts/kg.py load kg-export.json   # upsert; --replace to start clean
psql postgresql://kg:kg@localhost/kg -f db/queries.sql
```
Set `KG_DSN` to use another database. To run it on a server, see [docs/deploy-tencent.md](docs/deploy-tencent.md).

**Model:** `kg_node(id, label, subtype, name, props jsonb, content, embedding vector(1024))` and
`kg_edge(id, type, src, dst, props jsonb)`. The registry tables `kg_label` and `kg_rel_type` hold the ontology, and a trigger
rejects edges the ontology doesn't allow (e.g. Resource → USES_RESOURCE → Case). `kg_chunk` is reserved for long texts. `content` is a flattened text of each node, ready to embed.
Embeddings: Qwen3-Embedding-0.6B via `kg.py embed`, then `kg.py search "…"` (optional `requirements-embed.txt`; see [docs/development.md](docs/development.md#embeddings)).

## Tests
Run `./scripts/test.sh`. Setup, the database test and the manual Safari check are described in [docs/development.md](docs/development.md).

## Moving to Neo4j
```bash
python scripts/kg.py cypher kg-export.json > graph.cypher   # or the builder's 导出 Cypher button
cypher-shell -u neo4j -p <pw> -f graph.cypher
```
| Postgres | Neo4j |
|---|---|
| `kg_node.label` | node label (`:Case`) |
| `kg_node.subtype` | second label (`:ChildGrowthTheme`) + `subtype` property |
| `kg_node.props` | node properties |
| `kg_edge.type` / `props` | relationship type / properties |

## Changing the ontology
Edit `ontology/ontology.json`, then run `python scripts/sync_builder.py` and `python scripts/kg.py init` (re-registers it). Existing data stays valid.

教师可使用[三套工作流](skills/README.md)。自研系统接入见[只读 API 与 OpenAPI](docs/agent-api.md)。

应用开发者可使用[Python SDK 和命令行](sdk/README.md)。各客户端支持情况见[验证记录](docs/client-validation.md)。

## 独立交付与迁移

新园空库安装、同园加密备份及异机恢复见[园所交付手册](docs/portable.md)。
