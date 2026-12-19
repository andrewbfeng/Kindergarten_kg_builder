# 外部 AI 的可选混合检索

在[共享编码](shared-search.md)部署中，给指定的 MCP 服务增加只读工具 `search_knowledge` 和 `get_teaching_context`。默认关闭。已有三个查询、两个可选投稿工具和教师网站的行为不变。教师电脑不需要模型。

## 调用

传入 `{"query":"孩子睡不着","label":"Case","limit":3}`。查询限 1–200 字，`label` 可省略，`limit` 为 1–20，默认 10。返回示例使用仓库样例图谱。

```json
{
  "nodes": [
    {"id":"cs-nap","label":"Case","name":"午睡前的“渐暗”过渡","match":"semantic"}
  ],
  "mode":"hybrid",
  "fallback":null
}
```

- 每个节点只出现一次。标题完全匹配优先，其次为标题包含、其他字段字面匹配和仅语义命中。同组按余弦相似度降序、ID 升序。首版对小型园本库精确扫描，语义门槛暂定 0.50，换模型或扩大数据前重新评估。
- `match` 为 `keyword`、`semantic` 或 `both`。没找到依据时返回空数组，请勿编造引用。
- `mode=keyword` 时，`fallback=encoder_unavailable` 表示编码器未配置、忙、响应异常或超过 3 秒，`index_pending` 表示该范围有资料但尚无可用向量。部分补齐期间，未编码记录仅参与字面匹配。降级仍使用相同的对外字段与撤回规则。数据库不可用或范围不符时直接报错。
- 每个 MCP 进程同时最多发起一次编码，等待时不占数据库连接。沿用 MCP 入口并发限制。请求只将查询文本和检索指令发给本机编码器，禁止在提问中输入个人信息。

## 一次查询教学资料

在支持 MCP 的客户端调用 `get_teaching_context`。例如，中班教师想了解午睡案例和可用的社区资源，可以传入以下参数。

```json
{"topic":"午睡","age_group":"中班","prefer_community_resources":true,"limit":1}
```

- `topic` 必填，1–200 字。先用上面的混合检索查案例。可选 `age_group` 使用托班、小班、中班、大班、混龄或本体中的完整值，例如「中班 4-5」。指定后只选明确标有该年龄段的案例。省略则不限年龄。
- `limit` 限制起始案例数，默认 3，范围 1–5。年龄筛选早于数量限制。`prefer_community_resources` 默认关闭，开启后同层社区资源优先，仍保留园内资源。若指定年龄段，排除明确只适合其他年龄段的资源，保留「全园」和未注明的资源。教师仍需现场确认可用性和安全条件。
- `cases`、`activities`、`resources`、`guidelines`、`theories`、`philosophies` 分别列出案例、活动、资源、指导原则、理论和办园理念。每条包含 `id`、`name`、`label`、`fields`、`source`、`version`。案例另有 `match`。资源安全提示见 `fields.safety_notes`。未找到的类别为空数组。只将返回的资料作为引用，另列 AI 建议，不补写缺失的安全结论和政策条款。
- `relations` 中的 `src`、`type`、`dst` 保留原方向。同一资料仅出现一次，可有多个引用关系。从案例沿活动、资源、指导、理论和理念关系最多展开两层，也可追溯非案例资料的上级节点。不会反向查找其他案例。所有节点和关系在同一只读快照中核对，未通过过滤的节点不能成为中转点。
- 最多 24 个节点、48 条关系，结构化结果限 32 KiB（不含 MCP 协议封装）。超出预算或案例上限时 `truncated=true`，请缩小主题范围。未返回某项资料不表示该资料不存在。`mode` 和 `fallback` 与混合检索一致。

### 回到 Builder 核对

将 `source`（如 `/#kg=demo&node=cs-nap`）拼到管理员指定的教师网站根地址。在浏览器中打开后，使用对应环境的账号登录。节点 ID 位于 URL 片段，登录时不会发送给服务端。页面只从当前账号已有权读取的图谱定位节点，图谱不符或节点已移除时会提示。链接不含凭据，不能替代授权。

`version` 是节点 ID、名称、类型和可分享字段的内容摘要。再次调用时对照同一节点的版本，若不同应重新核对引用。它不包含私有字段、关系或排序信息。Builder 展示当前原文，不保存历史快照。关系变更请另行对照 `relations`。

### 本地对照

用下文固定题集的测试库和共享 Qwen3-Embedding-0.6B，按上面示例查询。对照组先调用一次 `search_knowledge` 选中 `cs-nap`，再用 `related_nodes` 展开两层出边，排除指向案例的边，按 ID 去重后逐条调用 `get_node`。仅在无敏感信息的样例库里这样对照，旧工具的字段权限有差异。

本地 MCP SDK 内存传输下，两种方法得到相同的 10 个节点 ID。预热后交替运行各 6 次，逐条查询共 19 次工具调用（1 次检索、8 次关系查询、10 次详情），耗时中位数 191.6 ms。一次查询用 1 次工具调用，中位数 170.6 ms。结果只供回归参考，不计公网、TLS 和模型决策时间。

## 数据边界

[独立迁移](../db/ai_search.sql)只读取已发布的节点。对外视图使用名称和按类型列出的教学字段。新增属性默认不进入索引。网页向量、整段 `kg_node.content`、教师信息、人员资源、媒体、私密对话和结构化脑图都不作为向量输入。活动的 `props.content` 是允许的教学正文。视图排除异常结构、过长文本和命中常见联系方式、姓名提示或链接模式的记录。检查范围包括 ID、标题和选中的内容。

**自动规则不能识别所有姓名，也会误拦。** 首次启用前逐条确认可外发范围，后续在发布和编辑时审核。管理员可向 `kg_ai_withheld(id)` 插入需排除的节点 ID，提交后新工具立即不可见，复核通过后删除对应排除记录。源内容变化后旧向量按指纹立即失效，索引进程下轮清理。删除和重新导入图谱不会恢复已撤回 ID 的访问。

这些限制针对新工具。原有 `search_nodes`、`get_node` 和 `related_nodes` 仍遵循原共享策略。需要对所有客户端撤回的资料应从已发布图谱移除或关闭相应访问，不能仅写排除表。已有令牌会看见启用的新工具，开通前核对授权范围。

## 仅在独立 DEMO 开通

从 #44 升级时，先在目标库重跑新版 `db/ai_search.sql`，为视图追加结构化字段。不要再次插入范围记录。原有向量和撤回清单保留。确认 MCP 角色有 `kg_triple` 的 `src`、`type`、`dst` 列读取权限（见 [MCP 授权清单](mcp.md#云端配置)）。同步升级目标 MCP 和教师网站的 `builder/index.html`、`web/login.html`。共用登录页由旧版服务提供时，请先登录对应账号，再打开引用链接。不要为了保留登录片段修改正式服务。

1. 确认无待验收部署。按[部署手册](deploy-demo.md)备份和校验，核对独立集群、库名、角色、程序版本及正式服务 PID。保持共享模型、正式服务及数据库不变。先在隔离测试库演练。以下示例假定 PostgreSQL 使用 UTF-8，已安装 pgvector 和图谱表。
2. 使用目标库所有者在仓库根目录运行下列 psql 脚本。替换角色为该库现有的索引和 MCP 角色。首次绑定范围时若已有记录，应停止并检查原值，禁止覆盖。重复应用 DDL 可单独执行 `db/ai_search.sql`。

```sql
\set ON_ERROR_STOP on
BEGIN;
\i db/ai_search.sql
INSERT INTO public.kg_ai_scope(scope) VALUES ('demo');
GRANT SELECT ON public.kg_ai_scope TO kg_demo_index, kg_mcp_reader;
GRANT SELECT ON public.kg_ai_source TO kg_demo_index;
GRANT SELECT, INSERT, DELETE, UPDATE (fingerprint, embedding)
    ON public.kg_ai_vector TO kg_demo_index;
GRANT SELECT ON public.kg_ai_current TO kg_mcp_reader;
COMMIT;
```

3. 按上节人工核对并排除记录。只更新 DEMO 检索单元的独立程序目录，包含同版 `scripts/kg.py`、`scripts/search_service.py`、`ontology/ontology.json` 和按共享手册放置的 `isolated.py`。不要原地覆盖共享目录。保留原身份、凭据、私有查询套接字和编码路径，给该检索单元增加 `KG_AI_SEARCH=demo`，确认 `KG_SEARCH` 由隔离程序限定为 demo。重启该单元。每轮网页索引后按两条一批补齐外部向量，使用同一编码器，轮间等待 30 秒。核对以下统计及图谱指纹。

```sql
SELECT scope, count(*) AS visible, count(embedding) AS indexed
FROM public.kg_ai_current GROUP BY scope;
```

4. 按 [MCP 部署清单](mcp.md#云端配置)更新 DEMO MCP。保留 `KG_MCP_SCOPE=demo`，增加 `KG_AI_SEARCH=demo` 和指向现有 `encode.sock` 的绝对路径 `KG_ENCODER_SOCKET`。仅在该单元的 systemd drop-in 中用 `SupplementaryGroups=` 添加原编码组，勿放宽套接字权限或授予另一库凭据。重启此 MCP，刷新客户端。不要将 MCP 指向网站的 `query.sock`。正式启用需在单独获准后独立执行，使用独立角色、库和 `live` 范围。
5. 用中班午睡示例核对案例 ID、引用链接、资源排序、关系和版本。验收同义问题、精确名称和空结果，再验证两库令牌隔离、未审不可检索、编辑后旧向量不可用和撤回。仅在隔离环境用无效编码路径模拟降级，勿停共享服务。检查单模型 PID 和正式服务无变化。记录负载、响应耗时及各单元的 `MemoryPeak`、主机 `MemAvailable`。4 GB 主机需要单独实测。

## 回退与重建

先移除目标 MCP 的新增开关、编码路径和附加组配置，重启该 MCP，确认原工具可用。再移除目标检索单元的新增开关，恢复其原程序和配置并重启，核对单模型与两库隔离。撤销上面新增的授权，保留撤回清单。独立表不会影响旧程序。变更模型、向量格式或查询指令前先停用新工具和该库的外部索引，按共享手册协调模型升级，单独清空目标库的 `public.kg_ai_vector` 后重新补齐，切勿清空网页图谱表。

## 固定对照题

仅在一次性测试库加载 `data/sample_graph.json`，再加一条合成 Case，ID 为 `cs-arrival`，名称为「分离焦虑与入园适应」，目的为「帮助初入小班的幼儿获得安全感，逐渐适应集体生活」。按上面步骤补齐向量。使用相同账号、不指定类型、限制 3 条，依次调用 `search_nodes` 和 `search_knowledge`。核对前三条 ID，分别记录请求耗时和降级状态。

| 提问 | 预期 |
| --- | --- |
| 早上孩子进园一直哭怎么办 | cs-arrival |
| 孩子睡不着 | cs-nap |
| 饭前怎样清洁双手 | cs-handwash |
| 搭积木 | rs-blocks |
| 午睡 | cs-nap |
| 唱着儿歌洗手 | cs-handwash |
| 航天器轨道设计 | 空 |
| 股票行情分析 | 空 |

这组小样本用于回归检查。上线前还需用获准的匿名教师问题另做独立评估。
