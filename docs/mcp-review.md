# 教师与 AI 共创 · 投稿和审核

MCP 默认只开放三项查询。管理员在指定环境开启投稿后，刷新客户端的工具列表，增加 `save_draft` 和 `list_drafts`。HTTP 和 stdio 使用同一套个人令牌和审核流程。客户端若有工具白名单，需要加入这两个名字。建议让 AI 先展示变更，由老师确认后再调用写入工具。

## 提交与修订

可以让 Agent 帮忙准备一份案例和第一次活动。请它先检查名称、目标和关联方向，确认内容中没有幼儿个人信息。下面是 `save_draft` 的完整参数示例。

```json
{
  "draft_id": "rain-week-1",
  "revision": 0,
  "nodes": [
    {"id": "cs-rain", "label": "Case", "props": {"name": "寻找雨的声音", "purpose": "分辨不同材料上的雨声"}},
    {"id": "ac-listen", "label": "Activity", "props": {"name": "听窗边的雨", "question": "雨落在哪里最响？"}}
  ],
  "edges": [
    {"id": "rain-first", "type": "HAS_ACTIVITY", "from": "cs-rain", "to": "ac-listen", "props": {"sequence": "1"}}
  ]
}
```

- 每个账号自选唯一的 `draft_id`，首次提交返回 `pending` 和版本 1。请求中断先查状态，避免重复提交。若同名稿已结案，另取新稿号。
- 调用 `list_drafts`，传入 `{}` 查看自己的待审稿。传 `{"status":"approved"}` 或 `{"status":"rejected"}` 查询已通过或已驳回的稿件。默认返回 10 条，最多 20 条。翻页时用最后一条的数字 `id` 作为 `after`。
- 修改时再次调用 `save_draft`，传入相同稿号、当前 `revision` 以及完整的 `nodes` 和 `edges`。仅本人待审稿可改，版本不符时先重新读取，禁止自动覆盖。DEMO 共用身份，所有持有该令牌的人都能修改同一批待审稿。
- 只新增节点和关系。可只提交关系，端点须已获 AI 共享授权或在同一份稿中。每个 ID 可用字母、汉字、数字、下划线、点和连字符，最长 128 字符。使用[本体](../ontology/ontology.json)规定的类型、方向和属性。节点仅开放名称和[可共享字段](../scripts/reviews.py)，请勿提交教师、私密对话或媒体地址。整个 MCP 请求上限 16 KiB，过大时请分稿并先发布和授权被引用的节点。
- 投稿、查询自己的稿件都不会更改正式图谱。待审内容仅保存在独立的数据库表，常规图谱、导出、向量索引和 MCP 图谱查询都看不到。

## 在 Builder 审核

登录已开启投稿的教师网站，先保存改动，点顶部「待审核」。普通教师可查看自己的待审稿。管理员和指定教研员可查看全部，核对稿号、版本、节点属性、关系和方向，再点击「通过并发布」或「驳回」并确认。正式账号需另一位审核人处理自己的投稿，DEMO 可自审。审核权限只由 Web 服务控制，MCP 没有发布工具。

**通过后只发布到园内图谱。** 要从 AI 图谱查询工具读取新资料，管理员还需[单独批准共享](ai-access.md)。启用[共享管理](ai-access.md#在-builder-管理共享)后，可在审核结果中点「查看 AI 共享」核对。指定教研员只能审核，不能授权。投稿人仍可查看自己的稿件记录。

通过时必须补齐必填字段。服务在同一事务中锁定稿件、核对版本和最新图谱，新增节点、关系并记录审核结果。与已发布 ID 或关系冲突时保留待审状态，由作者修改。审核人不能覆盖别人刚改过的稿件。驳回后不会进入图谱。启用语义检索的站点仍需等待后台更新向量。原有 Builder 直接编辑图谱的权限不变。

## 管理员开通

1. 按 [MCP 配置](mcp.md) 先开通查询。备份目标数据库和程序。仅在该库由所有者执行 [db/mcp_drafts.sql](../db/mcp_drafts.sql)，可重复执行，无需运行 init。示例角色名称须替换为该库已有的专用角色。MCP 角色须为非所有者，保留默认只读事务和原有查询权限，显式读写事务只给投稿使用。禁止授予图谱表写权限和审核列写权限。

```sql
GRANT SELECT (id,author,draft_id,graph,revision,status),
      INSERT (author,draft_id,graph), UPDATE (graph,revision,updated_at)
    ON public.kg_mcp_draft TO kg_mcp_reader;
GRANT SELECT (id,author,draft_id,graph,revision,status,updated_at),
      UPDATE (status,reviewer,decided_at) ON public.kg_mcp_draft TO kg_demo_web;
```

2. Web 和 MCP 都需要同版本的 `scripts/kg.py`、`scripts/reviews.py`、`scripts/service_guard.py` 和 `ontology/ontology.json`。MCP 还需要同步同版本的 `scripts/knowledge.py`。同步 Builder、Web 和 MCP 主程序，并在 MCP 虚拟环境重新安装 `requirements-mcp.txt`。独立 DEMO 需要同步 `deploy/demo/demo_gate.py`、`demo_ops.py`，确保分流允许 `/api/reviews` 并备份新增模块。
3. 先在 Web 再在 MCP 的服务环境设置 `KG_MCP_DRAFTS=demo` 或 `live`，必须与该实例 `KG_MCP_SCOPE`、目标数据库一致。正式 Web 单独设置 `KG_REVIEWERS=T02,T03`（举例），只填写已授权教研员的账号编号，留空则正式环境仅 OWNER 可审核。重启对应服务，刷新客户端。人员变更时同步调整授权并撤销旧令牌。
4. 在隔离演示库提交样例、修订、重启和审核，核对审核前后搜索结果、关系和稿件版本。正式库保持原状。先小流量验证[过载保护](availability.md)。回退时先关闭 MCP 的投稿开关，再关闭 Web 审核开关并重启，保留稿件表。若需禁止全部访问，按 MCP 文档关闭入口。恢复备份须保留稿件和图谱的一致时间点，避免恢复已撤销的令牌。
