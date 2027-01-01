# 园内发布和 AI 共享

在 Builder 保存知识或通过稿件，会把内容放进园内图谱。**允许 AI 查询需要园方管理员单独批准当前版本**。例如一条案例引用两条资源，要让 AI 看到三条资料及关联，需要共享三个节点，再共享两条关系。老师可继续通过网站使用未共享的资料。

| 管理员设置 | 已登录的园内网站 | 持有效令牌的 AI |
| --- | --- | --- |
| `internal` 仅园内（默认） | 可见 | 不可查 |
| `agent` 允许授权 AI | 可见 | 仅可查通过过滤的字段 |
| `public` 园方认定可公开 | 可见 | 同上，仍需令牌 |

`public` 只记录分类。系统不会向互联网发布内容，也不会主动把整份知识库发送给平台。客户端实际调用时能拿到返回内容，使用第三方平台前仍需核实其数据处理规则。当前所有同库有效令牌共享这一范围，不支持按客户端细分。

## 在 Builder 管理共享

功能默认关闭。管理员启用后，登录教师网站，打开顶部「AI 共享」，或从案例详情和审核通过后的「查看 AI 共享」进入。未保存的改动请先保存。待审稿仍在「待审核」，通过后新内容默认仅园内。

1. 在「① 资料」里选择案例。清单包含该案例、直接关联的分次活动，以及案例或这些活动使用的资源，重复资源只显示一次。可按名称或 ID 缩小范围。展开检查名称、类型、ID、可共享字段及关联。留意共用资源，操作也影响其他引用它的案例。
2. 正式库只有管理员能操作，教研员的审核权限不包含共享。DEMO 共用账号每次操作都需另填独立管理码。选择「授权 AI」或「撤回共享」，逐条勾选，或在总览、案例清单和搜索结果上方点击「全选 N 条」。N 是当前筛选和操作下可勾选的总数，已有部分勾选时会补齐。只想处理一个案例时，请先选定案例，避免选入其他资料。点「清空选择」可取消全部勾选。核对数量与脱敏情况后确认。更改筛选或刷新会取消所有勾选。未勾选的内容保持原状。页面不会授予 `public` 分类，该分类仍用命令行管理。
3. **仅园内**的资料不会进入 AI 查询。**关键词可查**时已可按名称检索。启用[外部索引](ai-search.md)后等待后台补齐，刷新查看。**向量已就绪**指当前外发文本已有对应向量，实际检索模式仍取决于编码器和 MCP 配置。网页搜索使用独立索引。**人工排除**或**未通过共享检查**时，管理员应检查排除清单、字段格式、长度及个人信息，禁止绕过过滤。
4. 任一版本过期或不再符合条件，整批回滚。网络异常时先刷新核对状态。撤回立即阻止后续查询，无法删除客户端之前取得的副本。
5. 在「② 关系」核对方向、类型、两端名称、ID 和授权状态，按需授权或撤回。选定案例时显示直接关联及分次活动使用资源的关系。其他关系或资料可在总览按 ID 查找。两端均可查的待授权关系才可勾选授权。撤回关系不影响资料本身。人工排除导致暂停的关系仍可撤回。关系属性不对外提供。

没有「② 关系」时先核对版本和迁移。旧库仍沿用出向关系随起点授权的规则，补关系会重置起点授权。

### 处理未通过共享检查的资料

登录园内网站，打开「AI 共享 → ① 资料」。按名称或 ID 搜索，红色状态下方显示需要检查的字段和建议。提示只列类别与字段，不复述命中的内容。检查覆盖节点 ID、名称及允许外发的教学字段。仅园内的照片地址、负责人、对话等不会作为共享正文。

| 提示 | 处理方式 |
| --- | --- |
| 疑似带姓名的称呼 | 由管理员逐条复核。未启用独立关系授权或同时有其他限制时，请先处理其他限制。 |
| 联系方式、网址或邮箱 | 核对标出的字段，改用不指向个人的描述，移除不必要的联系方式和链接。合并文本也会检查跨字段拼接的号码。 |
| 合并文本太长 | 名称和共享字段合计最多 4096 个字符，含分隔符。请精简或按实际活动分次记录。 |
| 名称为空或格式异常 | 填写名称，核对是否为文本或文本列表。导入格式错误请联系管理员。 |
| 人工排除、环境不一致或旧授权需复核 | 联系管理员检查排除记录、绑定和旧授权。环境不一致时停止操作。旧授权需复核时先撤回，再审查。 |

可直接修正的条目点「前往修改」，在原节点编辑后点「保存并复查」。这会修改园内图谱，保存成功后自动重新读取共享状态。也可使用「重新检查」只读刷新。检查通过后仍需管理员按版本授权，相关关系另行核对。检查不替代人工脱敏。普通教学短语如“引导小朋友观察”“请老师准备”可通过，含具体人物称呼或联系方式的内容仍会受限。

### 逐条复核与可选模型

“每个小朋友”之类的泛称也可能触发人物提示。已启用独立关系授权的库中，只有人物提示、没有其他拦截项的园内资料显示「待人工复核」。管理员点「逐条复核」，核对 ID、名称、待共享字段和关联。若已脱敏，点「已核实脱敏，授权此条」。无需改写原话。存疑时关闭窗口，保持园内可见。发现可识别信息请先修改再复查。DEMO 需要先填独立管理码，关闭复核窗口后清空。关系另行授权。

模型辅助默认关闭。配置后，管理员还可对普通「仅园内」资料点「隐私审核」。预览仅在园内进行。只有点击「请 AI 辅助审核」并确认后，Web 才会向指定服务发送单条资料的名称、类型、子类型和预览中的共享字段。不会附带节点 ID、关系、园内对话、媒体字段或整份图谱。**这些字段本身仍可能含个人信息**。只有园方批准接收待审核数据的服务才可配置，优先使用受控的校内服务。不要把未获批准的数据发给第三方。

推荐使用[系统设置](model-settings.md)管理模型和审核开关。未启用网页管理时，也可沿用以下环境变量模式。仅在目标 Web 进程的受限环境文件中配置。不要把密钥放进共享环境、模型进程、浏览器、日志或 Git。示例保持关闭。

```ini
KG_AI_REVIEW_ENABLED=false
KG_AI_REVIEW_BASE_URL=https://review.example.org/v1
KG_AI_REVIEW_MODEL=
KG_AI_REVIEW_API_KEY=
KG_AI_REVIEW_TIMEOUT=10
```

使用受信任的 HTTPS OpenAI 兼容地址，服务端追加 `/chat/completions`，不跟随跳转。填写模型和独立密钥，设置 `KG_AI_REVIEW_ENABLED=true` 后重启 Web。网络操作超时可设 1 至 30 秒，建议低于反代和 Web 超时。配置缺失或不合法时仅人工复核。关闭时移除配置并重启，已有待复核条目仍可人工处理。

模型仅给出未发现明显风险、疑似姓名、上下文可识别或存疑等分类，页面按类别显示建议。服务只存当前版本的分类或处理状态。请求开始即将此条转入逐条复核，结果不会授权，超时、异常回答或中断也可人工处理。页面超时请刷新核对。其他未送审且无人物提示的资料仍可人工核对后批量授权。全选、普通授权和命令行不能代替逐条复核。资料变更、撤回后旧复核失效。核对时不要依赖模型或规则保证识别所有隐私。

### 共享人力资源的岗位和教学用途

已启用独立关系授权的库中，人力资源（Resource/Human）需要逐条审核。正式库仅管理员操作，DEMO 每次需输入独立管理码。全选、普通授权和命令行批量审批均不包含岗位。

1. 在「AI 共享 → 资料 → 授权 AI」查找「待审核岗位」。展开「核对关联」，确保 ID、岗位和关联组合不会识别具体个人。若 ID 含姓名拼音、工号或能推断出个人，请保留在园内。不符合匿名 ID 要求或已人工排除的记录不能审核。
2. 「AI 可见名称」预填园内名称。若只有岗位和用途，可直接保留「园内水电工师傅（材料与结构咨询）」或「家长义工（参访带队）」。若有个人信息，在框里改为概括性岗位和用途，或选固定匿名岗位替换整段文字。编辑只改变本次拟共享的名称，不改园内节点。
3. 名称限单行 80 字，最多含 4 个数字。可使用中英文、空格、括号、中文引号、书名号、顿号、逗号、句号、冒号、分号、问号、感叹号、省略号、破折号、间隔号、&、斜杠和连字符。例如「蝴蝶谷工作人员／讲解员（客座专家，“请进来”）」可以保留完整标点。
4. 点击「确认共享岗位」，核对弹窗中的名称和 ID。若提示某个字符不支持，输入框会选中原文中的该字符，修改后重试。邮箱、网址、疑似联系方式或证件信息、超出数字限制等须先删除或改写。若仅提示称呼可能识别个人，请先删除具体姓名。只有核实为通用称呼且结合 ID 和关联仍无法识别个人，才能点击「已核对，确认共享」。修改文字后要重新核对，DEMO 每次提交都要输入独立管理码。规则无法识别所有姓名，存疑时保留在园内。
5. 本库所有有效令牌可查询审核后的名称、ID、类型及系统版本等元数据。AI 搜索与向量只使用确认后的文字。园内备注、联系方式字段和其他属性不会随附，也不会调用外部模型。关系须在「② 关系」另行授权。
6. 修改园内节点或撤回共享会使岗位和关联授权失效。要修改共享名称，先撤回，再重新逐条授权。MCP 不能修订人力资源。

### 从 #112 升级岗位名称检查

按下方既有库迁移步骤依次执行 db/ai_search.sql 和 db/ai_sharing.sql，同步更新 Web 与 Builder。用隔离库测试中文标点原样保留、特殊字符位置、通用称呼再次确认和敏感信息拒绝。核对新函数 kg_ai_role_issue(text) 的执行权限。既有授权不自动重审或改写。若迁移前后可见集合有变化，回滚事务并排查，禁止自动补授权。保留现有模型配置与权限。

### 从 #110 升级人力资源共享

按下节既有库流程在同一事务执行两份 SQL，应用前后比对可见节点、关系、审批版本和向量。保留原有固定岗位授权，不新增模型权限，无需更改模型配置。Web、Builder 与数据库须配套更新。用隔离数据验证保留原名、改写、固定岗位、隐私拦截、旧版本冲突与撤回，线上只读核对。回退时保留逐条审批记录和新过滤规则，暂停共享写入直至确认旧版兼容。

### 从 #101 升级共享检查

该流程也适用于从 #104、#110 或 #112 升级。把下方 kg_web 替换为该库独立 Web 角色。只读网站省略新增授权。先在隔离库演练。逐库暂停交付和写入，确认没有 pending，核对角色、图谱、授权、向量与可恢复备份。使用同一合并提交的文件，停目标库 Web、MCP 及 AI 索引写入，在仓库根目录用库所有者执行。示例仅限已启用 #101 的 DEMO，正式库另行批准并将绑定检查改为 `live`。禁止执行 init 或改写绑定。

```sql
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.kg_node, public.kg_edge, public.kg_ai_access, public.kg_ai_withheld,
           public.kg_ai_scope, public.kg_ai_edge_access IN SHARE ROW EXCLUSIVE MODE;
DO $$ BEGIN
    IF (SELECT array_agg(scope) FROM public.kg_ai_binding) IS DISTINCT FROM ARRAY['demo']::text[]
    THEN RAISE EXCEPTION 'Wrong scope'; END IF;
END $$;
CREATE TEMP TABLE before_nodes ON COMMIT DROP AS TABLE public.kg_ai_source;
CREATE TEMP TABLE before_links ON COMMIT DROP AS TABLE public.kg_ai_link;
\i db/ai_search.sql
\i db/ai_sharing.sql
GRANT SELECT ON public.kg_ai_preview TO kg_web;
GRANT EXECUTE ON FUNCTION public.kg_ai_note(text,text,text,text) TO kg_web;
DO $$ BEGIN
    IF EXISTS (TABLE before_nodes EXCEPT TABLE public.kg_ai_source)
       OR EXISTS (TABLE public.kg_ai_source EXCEPT TABLE before_nodes)
       OR EXISTS (TABLE before_links EXCEPT TABLE public.kg_ai_link)
       OR EXISTS (TABLE public.kg_ai_link EXCEPT TABLE before_links)
    THEN RAISE EXCEPTION 'Visible knowledge changed'; END IF;
END $$;
COMMIT;
```

两份 SQL 须按顺序在同一事务执行。保留已有角色授权，不授予服务账号 `kg_ai_screen` 和审批表的读取或写入权限。若数据库收紧了默认函数执行权限，核对使用这些视图的角色对纯文本检查函数 `kg_ai_risk(text,boolean)`、`kg_ai_role_issue(text)`、`kg_ai_role_safe(text)`、`kg_ai_reviewable(jsonb)` 和 `kg_ai_checks(text,text,text,jsonb,boolean)` 的 EXECUTE 权限。原有审批不因教学短语规则调整而扩大。核对管理员命令行工具、Web、MCP 及 Builder 均同步更新。

新预览视图与审核函数仅授予管理共享的 Web 角色。若不启用模型，可暂不授予 kg_ai_note 的执行权限。线上只读比对原有查询、授权和向量。使用隔离库合成数据演练修改复查、岗位审批、普通用户拒绝、独立关系、撤回与旧版本冲突。失败时事务内回滚。提交后如需退回旧程序，保留新表结构、过滤规则及独立关系授权，关闭共享管理和 MCP 修订入口，复查权限后再开放，避免旧程序误改岗位原文。

### 启用与关闭

先完成下方的授权迁移并核对 `kg_ai_binding` 只有目标范围一行。已有 #101 的库先按上文升级检查。备份并校验后，使用所有者在目标库单独执行下列事务，替换为该库独立且非所有者的 Web 角色。新视图含园内名称与关联，禁止授予 MCP 或索引角色。

```sql
\set ON_ERROR_STOP on
BEGIN;
\i db/ai_search.sql
\i db/ai_sharing.sql
\i db/ai_relationships.sql
GRANT SELECT ON public.kg_ai_binding, public.kg_ai_status TO kg_web;
GRANT EXECUTE ON FUNCTION public.kg_ai_share(text,text,jsonb) TO kg_web;
GRANT SELECT ON public.kg_ai_preview TO kg_web;
GRANT EXECUTE ON FUNCTION public.kg_ai_note(text,text,text,text) TO kg_web;
GRANT SELECT ON public.kg_ai_edge_status TO kg_web;
GRANT EXECUTE ON FUNCTION public.kg_ai_share_edges(text,text,jsonb) TO kg_web;
COMMIT;
```

仅 Web 配置 `KG_AI_SHARING=demo` 或 `live`，须与 `KG_MCP_SCOPE`、登录环境及数据库绑定一致。Web 通过受限函数修改授权，不能直接写审批表。核对函数的所有者、固定搜索路径及权限，确保 PUBLIC 无执行权。只读 DEMO 可以省略 EXECUTE 和管理码。

DEMO 管理员可在受信任电脑的私有临时目录运行以下命令，生成 32 个随机字节对应的 43 位管理码及摘要。用密码管理器保管 `demo.key` 的内容，妥善清理临时文件。只将 `demo.env` 安全安装为 DEMO Web 的受限环境文件。禁止复用网站访问码或 MCP 令牌，禁止把明文放入服务器配置、日志、仓库或聊天。仅通过可信 HTTPS 页面输入管理码，代理禁止记录请求体。

```bash
umask 077
python3 - <<'PY'
import hashlib, secrets
key = secrets.token_urlsafe(32)
with open("demo.key", "x") as f:
    f.write(key)
with open("demo.env", "x") as f:
    f.write("KG_AI_DEMO_KEY_SHA256=" + hashlib.sha256(key.encode()).hexdigest() + "\n")
PY
```

缺少或格式错误的摘要会让 DEMO 仅可查看。轮换时生成新码，替换摘要后重启目标 Web。正式账号不使用此码。回退时移除目标 Web 的开关和摘要，重启并核对接口已关闭，撤销本次新增的函数执行权与视图读取权，保留原有绑定权限和审批记录。关闭页面不会撤回已授予的 AI 权限，必要时另按当前版本撤回。

### 从已有共享管理升级关系授权

已启用 #59 的库保留现有绑定和角色。先在隔离副本演练，再逐库安排维护，暂停该库的交付和写入，核对无 pending、备份可恢复、图谱指纹及唯一绑定。只对目标库操作，禁止执行 init。使用合并提交的 SQL、库所有者和 psql，在仓库根目录运行。替换目标范围和 Web 角色，正式库另行授权和执行。只读 Web 省略 EXECUTE 授权。

```sql
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.kg_node, public.kg_edge, public.kg_ai_access, public.kg_ai_withheld,
           public.kg_ai_scope IN SHARE ROW EXCLUSIVE MODE;
DO $$ BEGIN
    IF (SELECT array_agg(scope) FROM public.kg_ai_binding) IS DISTINCT FROM ARRAY['demo']::text[]
    THEN RAISE EXCEPTION 'Wrong scope'; END IF;
END $$;
CREATE TEMP TABLE before_links ON COMMIT DROP AS SELECT * FROM public.kg_ai_link;
\i db/ai_search.sql
\i db/ai_sharing.sql
\i db/ai_relationships.sql
GRANT SELECT ON public.kg_ai_preview TO kg_web;
GRANT EXECUTE ON FUNCTION public.kg_ai_note(text,text,text,text) TO kg_web;
GRANT SELECT ON public.kg_ai_edge_status TO kg_web;
GRANT EXECUTE ON FUNCTION public.kg_ai_share_edges(text,text,jsonb) TO kg_web;
DO $$ BEGIN
    IF EXISTS (TABLE before_links EXCEPT TABLE public.kg_ai_link)
       OR EXISTS (TABLE public.kg_ai_link EXCEPT TABLE before_links)
    THEN RAISE EXCEPTION 'Visible relationships changed'; END IF;
END $$;
COMMIT;
```

首次只保留迁移前实际可见的关系。重复执行保留撤回决定。旧版已经撤销的案例授权不会自动恢复。核对节点版本、授权和向量不变，确认 Web 只能通过视图和函数管理，MCP 仍只读原有的 `kg_ai_link`，不得访问关系审批表、管理视图或函数。同步 Web、Builder 和 MCP 后按下文验收。若事务失败则回滚并检查，提交后应用故障仅回退程序，保留新表、触发器和过滤视图，暂停共享操作直至新版可用。禁止用旧 SQL 覆盖过滤策略。

## 已启用独立关系授权的站点更新撤回逻辑

从 #116 升级时，先在隔离库用合成数据演练。确认旧版只与目标提交的 `kg_ai_share` 函数实现有差异，再暂停目标环境写入，备份并核对环境绑定、函数所有者、权限和共享指纹。用原架构所有者在目标库单事务执行同提交的 `db/ai_sharing.sql`（psql 加 `-X -v ON_ERROR_STOP=1 -1`）。无需重建授权或补发令牌。核对授权指纹和角色权限保持不变，配套更新 DEMO 交付基线。回退时以相同方式恢复已核对的旧版 SQL。旧站缺少前置迁移时按下节处理。

仅在隔离库实测批量撤回、过期版本拒绝和查询结果。撤回节点时仍检查环境、节点、当前授权和版本，跳过发布前的内容筛查。任何一项不匹配则整批回滚。再次共享仍需通过原有审查。

## 迁移和最小权限

新版 MCP 即使只开三个查询也必须迁移。缺表、权限不足、范围不符时工具拒绝查询，不能改回直读原表。首次升级会把存量节点设为仅园内，重复迁移保留现有审批和人工排除记录。

1. 先在隔离测试库演练。确认无待验收部署，核对目标数据库、角色、图谱指纹及可恢复备份。按 [MCP 配置](mcp.md#云端配置) 准备独立的 MCP 角色。**切换前关闭目标 MCP 入口，停止该库旧 MCP 和外部索引写入**。避免旧进程继续按旧策略读取。共享模式保留唯一编码服务和另一库全部进程。
2. 使用非服务账号的库所有者在目标库执行。以下示例仅适用于首次绑定的 DEMO。已有绑定先核对唯一一行确为 demo，省略 INSERT，禁止改写或清空绑定。迁移和授权放在同一事务，替换示例角色名。保留已有令牌表与投稿表的最小权限。

```sql
\set ON_ERROR_STOP on
BEGIN;
\i db/ai_search.sql
INSERT INTO public.kg_ai_scope(scope) VALUES ('demo');
\i db/ai_sharing.sql
\i db/ai_relationships.sql
REVOKE ALL ON public.kg_node, public.kg_triple, public.kg_edge FROM kg_mcp_reader;
REVOKE ALL ON public.kg_ai_scope FROM kg_mcp_reader;
GRANT SELECT ON public.kg_ai_binding, public.kg_ai_current, public.kg_ai_link TO kg_mcp_reader;
COMMIT;
```

3. 复核权限，尤其是角色继承、PUBLIC 和旧列授权。MCP 角色不得有原图谱表、旧视图、候选视图或审批表读取权限，不能是库或表所有者。可用 `has_any_column_privilege('kg_mcp_reader','public.kg_node','SELECT')` 等逐表检查，应为 false。Web、索引和 MCP 角色均不得修改审批表、禁用触发器或执行管理员命令。触发器由所有者安装，只负责自动撤回。开启向量时另按[混合检索](ai-search.md)授予索引角色权限。
4. 同步新版 MCP、网站和启用外部索引的检索进程。先核对空授权状态，再按下文批准本次复核的版本。上游样例、节点数量、客户端名称都不作为授权依据。不要在服务器再装一套临时触发器。

## 园方管理员命令行审查

在受控主机使用安装了 psycopg 3 的 Python，向单次管理员会话安全注入 `KG_AI_ADMIN_DSN`，显式指定库名，使用受保护的密码文件。不要把管理员连接交给 Web、MCP、共享 DEMO 账号或 AI 客户端。清单包含本地审查资料，用私有工作目录保存，勿放仓库、网站目录、聊天或日志。命令只输出环境、操作和数量，生成文件权限为 0600，拒绝覆盖现有文件。

```bash
umask 077
review_dir=$(mktemp -d)
python scripts/ai_access.py demo review "$review_dir/review.json"
```

逐条核对清单中的环境、ID、名称、子类型、可共享字段、关系类型和目标 ID。只保留确实批准的完整条目，另存为同目录的 `approved.json` 数组。不得修改条目字段。命令行只授权资料，列出的关系用于核对，关系另在 Builder 管理。自动过滤只是一道保护，仍需确认脱敏和使用授权。`eligible=false` 代表命中过滤规则或人工排除，禁止批准。不要为凑齐样例数量放宽规则。

```bash
python scripts/ai_access.py demo agent "$review_dir/approved.json"
```

- 同一批使用同一种设置。明确获准标记为可公开时才用 `public`。撤回时重新导出清单，保留要撤回的条目，使用 `internal`。任何条目过期、重复、环境错误或授权包含禁止共享记录，整批回滚。完成后安全清理本次清单。
- 新增、修改（包括私有字段）、删除重建会重置相关节点的授权。节点换版或重新授权使其两端涉及的关系授权失效，需另行核对。增删改关系只影响该关系。只更新向量或原样保存不影响授权。整表替换会清除已有授权。授权变更也会换版，不能重放撤回前的文件。
- 紧急排除可继续向 `kg_ai_withheld(id)` 写入 ID。它优先于审批。移除排除前先将节点设为 `internal`，以免恢复旧批准。再导出新清单复核。引用的内容摘要和授权版本号用途不同。
- 撤回提交后，所有新查询和后续索引读取立即过滤，旧向量在后台清理。已开始的查询可能仍使用原快照，已交付客户端的内容无法远程收回。个人历史稿件继续按本人身份管理，查询自己的稿件与读取图谱分开。

## 验收和回退

在隔离库验证未批准、批准、改写、重审、撤回和关闭混合检索。核对关键词、详情、双向关系、混合检索和教学资料五项查询，隐藏端点不返回、不可中转。验证[分批补关系](mcp-review.md#分批投稿后补关系)只允许按本人已通过新增稿引用未共享的历史节点 ID，不可凭他人稿件引用或读取园内内容。验证原始图谱指纹、教师网站和向量搜索不受授权操作影响。线上仅使用已获准的现有资料验收，不写测试稿件。

如需回退，先关闭受影响的 MCP 路径和外部索引。独立回退检索程序及 Web，保留审批、撤回和稿件数据。**不要重新开放会直读原图谱的旧 MCP，不要恢复旧的原表授权**。恢复备份或更换库后在重新对外服务前逐条复核，必要时先全部撤回。确认数据范围、触发器、令牌隔离与授权一致后才重开入口。

## 知识库健康检查

打开「AI 共享」，点击「知识库健康检查」。正式库仅管理员可查，DEMO 每次检查前须在底部填写独立管理码。无需勾选资料。检查只读，不会授权、撤销、发布或补建索引。已有勾选不会被提交。报告反映检查时的已发布数据，不含待审稿，关闭后重新检查可获取新状态。

- **全库**按当前版本统计，已发布总数等于受限、仅园内和已授权之和。受限包括待人工复核、人工排除及过滤未通过。仅园内可能是尚未批准，也可能是内容改动后授权已失效。核对脱敏字段后再决定是否重新授权。
- **已授权**再分向量待处理和就绪。待处理期间仍能查关键词。园内语义搜索用固定词「活动」探测本库已有服务，忙碌或超时可稍后重试。探测不检查外部客户端的认证、网络或实际 MCP 调用。模型不可用时 AI 可退回关键词查询。
- **按案例**查看是否有关联活动、活动内容空白的数量、直接关联中未共享的节点数（双向去重，含受限）及不可查询的直接关系数。两端资料都已共享时，仍可能有待授权关系。按需核对，禁止为了清零而扩大授权。

接口复用同源 POST /api/ai-sharing，单独提交 `{"check":"health"}`，DEMO 另带管理码字段 key。拒绝混用授权变更参数。返回计数、案例 ID 与状态和探测结果，不返回教学正文、管理码、版本凭据或命中资料。无需数据库迁移。
