# 教师与 AI 共创 · 投稿和审核

MCP 默认只开放三项查询。管理员在指定环境开启投稿后，刷新客户端的工具列表，按授权范围增加 `get_ontology`、`check_connection`、`validate_draft`、`save_draft` 和 `list_drafts`。另行开通修订后增加 `propose_revision`。HTTP 和 stdio 使用同一套个人令牌和审核流程。客户端若有工具白名单，需要加入已启用的工具名。建议让 AI 先展示变更，由老师确认后再调用写入工具。

## 提交新增稿与修改待审稿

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
- 只新增节点和关系。每个 ID 可用字母、汉字、数字、下划线、点和连字符，最长 128 字符。使用[本体](../ontology/ontology.json)规定的类型、方向和属性。节点仅开放名称和[可共享字段](../scripts/reviews.py)，请勿提交教师、私密对话或媒体地址。整个 MCP 请求上限 16 KiB，过大时请分稿。
- 投稿、查询自己的稿件都不会更改正式图谱。待审内容仅保存在独立的数据库表，常规图谱、导出、向量索引和 MCP 图谱查询都看不到。

### 分批投稿后补关系

关系的两端可分别来自本稿新节点、AI 当前可查的节点，或**同一库、同一账号已通过的新增稿**。例如案例和活动分两次投稿并通过后，可以直接提交关系稿，无需先共享正文或等待向量。

1. 用 `list_drafts(status="approved")` 翻页核对 `graph.nodes` 中的 ID 和类型。`approved` 表示稿件已发布到园内。`get_node` 只查 AI 可见的当前版本，查不到时不要重复建节点。旧关系中的端点、修订对象、待审稿和驳回稿不能作为本人新增节点的依据。
2. 用 `get_ontology` 核对方向和字段。例如 `HAS_ACTIVITY` 从案例指向活动，次序写成字符串。`SUPPORTED_BY` 可从案例、理念或资源指向理论。请老师确认后，用新稿号提交。下面示例假设两个 ID 已在之前的新增稿中通过，尚未建立这条关系。

```json
{
  "draft_id": "rain-links",
  "nodes": [],
  "edges": [
    {"id": "rain-first", "type": "HAS_ACTIVITY", "from": "cs-rain", "to": "ac-listen", "props": {"sequence": "1"}}
  ]
}
```

3. 提示端点不可用时，先核对账号、环境、ID 和稿件状态。其他账号创建的未共享节点可由老师在 Builder 中直接关联。系统不会向 Agent 确认不可用 ID 是否存在于园内。
4. 关系稿仍须人工审核。历史稿不反映当前图谱，请在 Builder 核对两端的实际节点。已删除端点或重复关系会阻止发布。通过后，新增出向关系的起点会恢复仅园内。若需要 AI 查询，请管理员在建图完成后复核共享范围，两端都共享后关系才可查。

已开通投稿的站点同步更新 MCP 的 `kg_mcp.py`、`knowledge.py`、`reviews.py` 和 Web 的 `reviews.py`，重启相应服务并刷新工具列表。无需数据库迁移或新增权限，原有已通过的新增稿可直接使用。

## 只读预检和续建

在已开通投稿的站点，先调用 `check_connection` 确认环境及可用工具。仅当返回 `summary_only=true` 时，使用 `list_drafts(status="approved", summary_only=true)` 查看本人已保存的节点 ID 和类型、关系 ID、类型、方向及修订目标。对 pending、rejected 分别重复，若 `next_after` 非空则作为下一次的 `after`。不要把摘要当作完整稿件覆盖保存。省略 summary_only 仍返回原稿，编辑前需核对最新版本。摘要中的关系不含属性，不能从中推断活动次序。

有投稿权限的客户端可以把新增稿或仅关系稿的完整参数先传给 `validate_draft`。新稿使用未占用的稿号，revision 为 0。修改待审稿时传最新版本及全部节点和关系，预检不适用于 propose_revision。工具在只读事务里检查稿号、版本、可引用端点和关系。先检查协议错误，再检查 `valid`。若为 false，按 `issues` 修正，带 index 的问题对应从 1 开始的关系序号。先修正稿件整体的 ID 或节点问题后再预检。

预检不会占用稿号或创建待审记录。它不能检查隐藏图谱里的所有冲突，也不会锁定版本。只有老师确认后才调用 save_draft，发布时仍须由审核人检查实际端点及必填字段。

## 投稿中断后

新版预检返回原稿号 `draft_id` 和 `issues[].code`。旧服务可能只给出消息。HTTP 成功时仍须检查工具错误和 `valid`，没有明确回执时不得推断写入失败。网关返回 413 时请求可能根本没进入工具。

| 已观察到的情况 | 下一步 |
|---|---|
| 当前会话没有 MCP 工具，或库不匹配 | 停止，核对客户端工作模式、工具开关和连接地址 |
| 401、403 或没有投稿工具 | 核对原连接的安全存储、授权和权限，勿把令牌贴入对话 |
| 413 或预检 `oversize` | 核实该批未保存，缩小该批预算并重算依赖。单项仍超限请老师决定如何修改 |
| `invalid` | 按稿号、节点或关系序号核对本体和字段。只修正相关项并重新预检 |
| `conflict`、驳回、版本或结构不一致 | 核对当前稿件，请老师决定如何处理，禁止自动覆盖或换号重投 |
| 429、503、超时、断线或其他不明确错误 | 停止写入，稍后只读核对进度。没有服务端证据时不要推断原因 |

用原账号和原库读取全部状态的摘要，匹配本地清单。已通过不重建，待审不覆盖，跨批端点未通过则等待。未查到标为未确认。核实原稿、排除仍在处理的请求后，再对剩余批次预检并征求确认。即使结构相同，摘要也不能证明正文一致。未保存内容只能从原对话或备份找回。

详见[按完整请求字节数分批和恢复的示例](../sdk/README.md#本地分批和恢复)。只在隔离环境注入超时和断线故障。

## 先查字段再录入

调用 `get_ontology`，参数为 `{}` 或 `{"label":"Activity"}`。查看 `labels` 下的 `properties`、`subtypes` 和 `revision_fields`。属性的 `key` 是写入键名，`required` 表示发布必填，`multi` 表示以数组提交，枚举值按 `options` 原样填写。关系请按 `relationships` 的 `from`、`to`、`sameLabel` 和属性定义填写。

例如，一次参访的目标、准备、过程和反思可分段写入 `Activity.props.content`，探究问题填 `question`，组织形式可选「个别」「小组」「集体」「亲子」。活动顺序可填在 `HAS_ACTIVITY.props.sequence`。资源由案例通过 `USES_RESOURCE` 引用。以原始资料为准，未记载的细节不要猜测。遇到字段错误先查本体，向教师说明无法保存的内容，避免为通过校验而只留下名称。

## 修订已发布节点

开通修订后，已获本库 AI 共享授权的节点可以由任一持有效令牌的教师提出修订。只能修改 `revision_fields` 里的教学属性，不能改名称、类型、子类型、ID、关系、媒体、私有记录或权限。未传的字段原样保留，不能清空值。数组按整个字段替换，须先核对现有内容。撤回或修改后，旧版本不能继续使用。

1. 先调用 `get_ontology` 和 `get_node`，检查当前内容并取得每个节点独立的 `base_version`。如果工具未开启或节点不可见，先联系管理员核对共享状态，勿借新 ID 重建节点。
2. 向教师展示原值与建议值。确认后使用**新稿号**调用 `propose_revision`。即使原始新增稿已通过，也可以对原节点发起修订。以下为参数示意，替换节点 ID、版本及正文。

```json
{
  "draft_id": "visit-detail-1",
  "revision": 0,
  "updates": [
    {
      "id": "ac-visit",
      "base_version": "从 get_node 原样复制",
      "props": {"content": "目标是了解蝴蝶怎样取食。分组观察并记录。", "question": "蝴蝶如何取食？"}
    }
  ]
}
```

3. 可在 `updates` 一起提交多次活动，每个节点只出现一次。整份请求含协议封装最多 16 KiB。新增和修订分稿提交。调用 `list_drafts` 核对保存结果，修订稿会带 `graph.updates`。修改本人待审修订稿，仍用 `propose_revision` 并传相同稿号、当前稿件 `revision` 和完整 `updates`。这个版本号与节点的 `base_version` 分开使用。
4. 审核人在「待审核」逐项核对原值和建议值。任何节点过期、撤回、被排除或已重新授权时，整批不能发布。重新读取最新内容，与教师核对后更新待审稿或驳回，禁止仅替换版本号自动重试。
5. 通过后原 ID、其他字段和关系保留，改动节点恢复仅园内。管理员在「AI 共享」复核后另行授权。先用关键词核对，再等待 AI 向量补齐。驳回不改原节点。历史稿件保留提交者自己提交的内容，查询本人的旧稿不能代表当前图谱内容。

## 在 Builder 审核

登录已开启投稿的教师网站，先保存改动，点顶部「待审核」。普通教师可查看自己的待审稿。管理员和指定教研员可查看全部，核对稿号、版本、节点属性、关系和方向，再点击「通过并发布」或「驳回」并确认。审核权限只由 Web 服务控制，MCP 没有发布工具。

- 正式管理员（OWNER）可处理标有「本人投稿」的新增稿和修订稿。请核对内容的准确性和隐私合规性，通过或驳回均需再次确认。任一步取消都会保留待审状态。系统记录投稿人、审核人和审核时间。
- 指定教研员的投稿须由管理员或另一位指定教研员审核。DEMO 仍可一次确认自审。
- 已开通投稿的站点只需同步更新 Builder 和 Web 并重启 Web。刷新页面即可处理原有待审稿，无需重新投稿、迁移数据库或调整审核人配置。

**通过后只发布到园内图谱。** 要从 AI 图谱查询工具读取新资料，管理员还需[单独批准共享](ai-access.md)。启用[共享管理](ai-access.md#在-builder-管理共享)后，可在审核结果中点「查看 AI 共享」核对。指定教研员只能审核，不能授权。投稿人仍可查看自己的稿件记录。

通过时必须补齐必填字段。服务在同一事务中锁定稿件、核对版本和最新图谱，按稿件类型新增资料或更新指定字段并记录审核结果。与已发布 ID 或关系冲突时保留待审状态，由作者修改。审核人不能覆盖别人刚改过的稿件。驳回后不会进入图谱。启用语义检索的站点仍需等待后台更新向量。原有 Builder 直接编辑图谱的权限不变。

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

### 可选的已发布节点修订

先完成[按版本共享迁移](ai-access.md#迁移和最小权限)和上述投稿配置，核对 `kg_ai_binding` 仅包含目标环境。已部署 #59 或 #61 的库只需新增下列只读视图和权限，无需重建表、改绑定或执行 init。备份并检查独立角色后，由所有者在目标库执行，替换示例角色。

```sql
\set ON_ERROR_STOP on
BEGIN;
\i db/mcp_revisions.sql
GRANT SELECT ON public.kg_mcp_editable TO kg_mcp_reader, kg_demo_web;
COMMIT;
```

- 此视图仅投影已授权且通过过滤的教学资料和当前节点版本。MCP 不需要读取审批表、原始图谱或 Builder 的共享管理视图。索引角色和 PUBLIC 不得读取新视图。保留原稿件列权限。
- 先升级 Web 和 Builder，后升级 MCP。仅目标 Web 和 MCP 设置 `KG_MCP_REVISIONS=demo` 或 `live`，与 `KG_MCP_SCOPE`、`KG_MCP_DRAFTS` 和库绑定一致。未设置时仍可查投稿本体，修订字段为空，无修订工具。无需改动 stdio 转发器和向量服务。刷新 Builder 和客户端工具列表。同时开启混合检索、投稿和修订时可写客户端应有十一项工具。
- 在隔离库测试批量补录、旧页面拒绝审批、驳回、冲突、发布后隐藏、另行授权与索引刷新。线上只做获授权的检查。回退时先关闭 MCP 修订入口，再关闭 Web 修订，保留稿件和数据。若有待审修订，切勿降级到无法识别修订稿的旧审核页面或旧投稿程序，必要时关闭目标库投稿与审核。停用后可撤销新增视图读取权，已发布的修改不会因关闭功能撤销。
