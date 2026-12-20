# 学校 AI 接入云端知识图谱

**使用者请从[Windows 与 macOS 接入指南](mcp-clients.md)开始。** 其中包含 Codex、Claude Code、VS Code Copilot、stdio 和自研 Python Agent 的配置与验证步骤。

学校 AI 可直接访问云端 MCP 服务，也可以启动一个本地 stdio 转接进程。两条路径都实时查询同一份云端图谱。老师电脑无需安装 PostgreSQL、下载图谱或加载向量模型。断网时无法查询。

```text
学校 AI（Streamable HTTP） ────────────┐
                                    ├─ HTTPS /mcp ─ 云端 MCP 服务 ─ 指定的 PostgreSQL 库
学校 AI（stdio） ─ 本地 Python 转接程序 ─┘
```

管理员先完成[云端配置](#云端配置)并告知用户对应的 HTTPS 地址。可用域名或证书覆盖的公网 IP。示例域名和路径需要替换。合并代码不会自动开通服务。

## 可选投稿与多人使用

默认三个查询工具保持只读。需要教师和 AI 协作时，按[投稿与审核](mcp-review.md)单独开通。服务配置、限流和故障恢复见[多人使用与过载保护](availability.md)。用浏览器直接打开 `/mcp` 或 `/mcp-live` 缺少令牌，返回 401 属于预期行为。网页登录请打开教师网站首页。验证连接请在 AI 客户端内执行。

## 申请与管理个人令牌

已启用[独立授权](agent-clients.md)时，请打开「连接 AI 助手」，按应用分别签发、查看到期状态或撤销。首次使用请参考[连接向导](mcp-clients.md)。以下规则适用于原账号令牌。

1. 用自己的访问码登录教师网站。在顶部打开「连接 AI 助手」→「管理原账号令牌」或旧版「MCP 令牌」，核对账号和图谱范围，点击「申请令牌」。离线版和未启用的环境没有此入口。
2. 完整令牌**仅在签发时显示一次**。点击「复制令牌」，填入自己 AI 客户端的安全设置。不要粘贴到聊天、工单或共享文档。关闭窗口后只能看到末四位和签发时间。
3. 每个账号同时只有一枚有效令牌，HTTP 和 stdio 都可使用。丢失令牌时点击「重置令牌」，复制新值并更新该账号的所有客户端。停止使用或怀疑泄漏时点击「撤销令牌」。从下一次请求起旧值失效，其他账号照常使用。若签发时网络中断，重新打开查看状态，必要时重置。
4. 管理员和教师各自使用独立账号。**DEMO 是共用登录账号**，使用同一枚演示令牌，登录同账号的人都可以重置或撤销它。它仅访问演示图谱，日志只能定位到 DEMO 账号。需要区分具体人员时请分配独立教师账号。

## 方式一 · 直接连接 HTTPS

在支持自定义请求头的学校 AI 后台为每位用户配置各自的 MCP 凭据。若平台只允许全校共用一个令牌，请改用各自的本地客户端。

| 设置 | 填写内容 |
| --- | --- |
| 传输 | Streamable HTTP |
| 服务地址 | 用管理员提供的完整 HTTPS 地址，末尾无斜杠。[双入口](#双入口)示例中 DEMO 用 `https://kg.example.org/mcp`，正式用 `https://kg.example.org/mcp-live` |
| 认证 | 在 Bearer Token 栏中只填令牌。若后台只支持自定义 Header，填 `Authorization: Bearer <个人令牌>` |
| 连接位置 | 由学校 AI 后端发起，避免向浏览器暴露令牌 |

此服务使用个人令牌和无状态 JSON 响应。仅支持旧版 SSE 或要求 OAuth 登录的客户端可改用下面的 stdio 方式（如支持）。

## 方式二 · 本地 stdio 转接

在运行 AI 客户端的机器上放置 [kg_mcp_stdio.py](../scripts/kg_mcp_stdio.py)。仅需 Python 3.11+ 和 MCP SDK。以下示例使用 macOS 或 Linux，Windows 对应解释器在 `Scripts/python.exe`。

```bash
python3 -m venv ~/.kg-mcp
~/.kg-mcp/bin/python -m pip install 'mcp>=1.30,<2'
```

将下列配置合入客户端。把两个绝对路径替换为本机实际位置。通过客户端的密钥管理功能或受保护的进程环境把自己的个人令牌注入 `KG_MCP_TOKEN`。示例假定客户端会把该变量传给子进程，若客户端过滤环境变量，请在其安全配置中显式传递。不要把令牌写进启动参数、URL 或共享配置文件。

```json
{
  "mcpServers": {
    "kindergarten": {
      "command": "/Users/teacher/.kg-mcp/bin/python",
      "args": ["/Users/teacher/kg_mcp_stdio.py"],
      "env": {
        "KG_MCP_URL": "https://kg.example.org/mcp"
      }
    }
  }
}
```

重启客户端，确认能列出下方三个工具。stdio 进程使用标准输入输出与客户端交换 MCP 消息，只向配置的 HTTPS 服务发起请求。不要给它数据库连接串、网站签名密钥或教师访问码。

## 联调与验收

选择已批准共享对应示例的 DEMO 实例，在客户端刷新工具列表并依次调用。

| 工具 | 参数示例 | 预期结果 |
| --- | --- | --- |
| `search_nodes` | `{"query":"午睡","label":"Case","limit":5}` | `nodes` 中包含 `cs-nap`，返回 ID、名称、类型和子类型 |
| `get_node` | `{"node_id":"cs-nap"}` | `props.purpose` 包含“平稳入睡” |
| `related_nodes` | `{"node_id":"cs-nap","relation":"USES_RESOURCE"}` | `edges` 列出午睡室和音乐资源，方向为 `src` 到 `dst` |

也可以问学校 AI “请用知识图谱查找午睡案例，列出使用的资源，附上节点 ID 作为依据”。核对实际工具调用和返回的 ID，避免只看模型生成的回答。

- 检索按名称和允许共享的属性值做不区分大小写的字面匹配，名称匹配优先。原有 `search_nodes` 只提供关键词检索。管理员可另行开通[安全混合检索](ai-search.md)，新增 `search_knowledge` 和 [`get_teaching_context`](ai-search.md#一次查询教学资料)。可省略 `label` 和 `relation`，具体取值见[本体](ontology.md)。关联查询同时查找入边和出边。
- 文本参数限 1–200 个字符。教学资料查询的 `limit` 默认 3，范围 1–5。其他查询默认 10，范围 1–20。无匹配时列表为空，详情 ID 不存在时返回工具错误。
- 未提供或错用令牌应收到 HTTP 401。HTTP 403 可检查客户端是否发出了非本机 Origin，421 可检查反向代理的 Host。证书异常请核对域名、信任链与系统时间，保留 TLS 校验。

## 云端配置

1. 先选定一份获准共享的图谱。正式和 DEMO 需要独立的进程、数据库角色、端口、入口和令牌。首轮联调建议使用 DEMO。每个实例只读取 `KG_MCP_DSN` 指向的库，客户端没有选库参数。云端无需打开公网数据库端口。
2. 核对并备份目标数据库。由架构所有者在该库执行 [db/mcp_tokens.sql](../db/mcp_tokens.sql) 创建独立令牌表。此脚本可重复执行，无需重新导入图谱。按下例授权，替换库名和现有 Web 角色 `kg_demo_web`。首次创建 MCP 角色时，通过安全渠道设置密码。已有 MCP 角色跳过 CREATE ROLE。复核两个服务的权限，限制其只能连接对应数据库。

```sql
CREATE ROLE kg_mcp_reader LOGIN;
ALTER ROLE kg_mcp_reader SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE kg_demo TO kg_mcp_reader;
GRANT USAGE ON SCHEMA public TO kg_mcp_reader;
GRANT SELECT (account, digest) ON public.kg_mcp_token TO kg_mcp_reader;
GRANT SELECT (account, generation, suffix, created_at),
      INSERT (account, digest, suffix),
      UPDATE (digest, suffix, generation, created_at), DELETE
    ON public.kg_mcp_token TO kg_demo_web;
```

**首次安装和旧版升级均需先执行[按版本授权迁移](ai-access.md)**，撤销旧图谱直读权限，再批准允许共享的资料。仅启用关键词查询也需要此步骤。

3. 升级目标网站的 `builder/index.html` 和 `scripts/webapp.py`，同时同步 `scripts/service_guard.py` 与 `scripts/reviews.py`，给该 Web 服务设置 `KG_MCP_SCOPE=demo`（演示）或 `KG_MCP_SCOPE=live`（正式）。未设置时入口和管理 API 均关闭。独立 DEMO 还需同步已审查的 `deploy/demo/demo_gate.py` 到运维目录，允许把已验证的 DEMO 会话转发到 `/api/mcp-token`。在对应 Web 单元的独立 drop-in 中配置环境变量，重载单元后重启目标 Web。只接入 DEMO 时不用调整正式网站和正式库。

4. 为云端 MCP 服务准备独立虚拟环境。部署时包含 `scripts/kg_mcp.py`、`scripts/knowledge.py`、`scripts/kg.py`、`scripts/service_guard.py`、`scripts/reviews.py` 及 `ontology/ontology.json`。更新后重装依赖。由服务管理器注入下表的私有环境变量，使用非特权账户运行启动命令。使用环境文件时保存在仓库外，权限设为 0600。

| 仅云端服务配置 | 说明 |
| --- | --- |
| `KG_MCP_DSN` | 必须显式指定数据库，例如 `host=127.0.0.1 port=15432 dbname=kg_demo user=kg_mcp_reader`，使用受保护的 PostgreSQL 密码文件或凭据管理器提供密码 |
| `KG_MCP_SCOPE` | 必填 `demo` 或 `live`，与对应 Web 服务及目标库一致 |

从 #33 升级时先停用共享入口，移除**服务端** `KG_MCP_TOKEN` 并重启 MCP。新版检测到旧配置会拒绝启动。客户端仍使用同名变量，值换成网页登录后申请的个人令牌。回退时关闭 MCP 入口，避免重新启用旧共享令牌。

```bash
python3 -m venv /opt/kg-mcp/venv
/opt/kg-mcp/venv/bin/python -m pip install -r requirements-mcp.txt
/opt/kg-mcp/venv/bin/python -m uvicorn kg_mcp:create_app --factory --app-dir scripts \
  --host 127.0.0.1 --port 18769 --no-access-log
```

5. 用可信 HTTPS 证书和 Nginx 转发到回环端口。建议使用学校专用域名并限制来源网络。以下配置放到对应的 HTTPS server 中，保留 SDK 的 Host 和 Origin 检查。若共用教师网站域名，独立维护这个精确匹配的 location，升级网站模板时确认它仍在生效。运行 `nginx -t` 成功后再重载。

```nginx
location = /mcp {
    client_max_body_size 16k;
    proxy_pass http://127.0.0.1:18769;
    proxy_set_header Host 127.0.0.1:18769;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header Cookie "";
    proxy_connect_timeout 2s;
    proxy_read_timeout 20s;
    proxy_next_upstream off;
    proxy_buffering off;
    access_log off;
}
```

6. 按上方用例验收。建议在 Nginx 对 `/mcp` 设置适合本校流量的限速。不要记录 Authorization、请求体、响应体或 URL 中的秘密。用两个独立账号分别测试，撤销一枚后，旧值应返回 401，另一枚仍可调用。检查 INFO 日志中的 `MCP authenticated`、环境和账号。校验存储暂时不可用时返回 503。

## 双入口

同一 HTTPS 站点可同时保留两套 MCP。使用同一张证书，Nginx 按精确路径转发。以下端口仅为示例，均只监听回环地址。客户端连接各自的 HTTPS 地址，不带末尾斜杠。

| 用途 | 外部路径 | 进程内路径 | Web 和 MCP 的 `KG_MCP_SCOPE` |
|---|---|---|---|
| 演示 | `/mcp` | `127.0.0.1:18769/mcp` | `demo` |
| 正式 | `/mcp-live` | `127.0.0.1:18770/mcp` | `live` |

保留上面的 `location = /mcp`，在同一 HTTPS server 增加下面的精确路由。将两段存放在站点外的受控配置片段中，替换 `deploy/demo/site.nginx` 的渲染结果时重新包含。保留 #40 的网页并发限制、鉴权分流及超时。两个 MCP 路由都应单独限流，禁止失败后重试另一个后端。

```nginx
location = /mcp-live {
    client_max_body_size 16k;
    proxy_pass http://127.0.0.1:18770/mcp;
    proxy_set_header Host 127.0.0.1:18770;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header Cookie "";
    proxy_connect_timeout 2s;
    proxy_read_timeout 20s;
    proxy_next_upstream off;
    proxy_buffering off;
    access_log off;
}
```

- 从 [MCP 单元](../deploy/kg-mcp.service) 分别建立两个独立服务，替换各自的工作目录、端口、虚拟环境、EnvironmentFile 和受保护的数据库密码文件。每个实例仅有本库的 `KG_MCP_DSN`、专用角色和独立令牌表。保留 `--no-access-log`，不要注入 `KG_MCP_TOKEN`。按[过载保护](availability.md)分别计算两个连接池及进程数的总预算。
- #40 默认仍为三项只读查询。每端独立选择是否[开启投稿审核](mcp-review.md#管理员开通)。仅迁移获准的库，按列授权。两套后端和 Web 都需要同版审核模块与并发保护模块，使用新版 `demo_gate.py` 放行 DEMO 的 `/api/reviews`。两端各自的 `KG_MCP_DRAFTS` 必须和本端范围一致，正式审核人员只在正式 Web 指定。投稿未通过时不会进入网页向量索引。MCP 的 `search_nodes` 仍按字面匹配，不占用[共享编码服务](shared-search.md)。
- 先 `nginx -t` 再重载。分别检查无令牌、串用令牌、已撤销令牌均返回 401。本端令牌只能查询本库，另一端停服时本端仍可用。分别核对工具清单（默认三项，投稿增加两项，混合检索和教学资料查询一起增加两项），测试稿只写在隔离测试库。回退投稿先关闭对应 MCP 的投稿，再关闭对应 Web 审核。发生身份或路由异常时关闭受影响的准确路径，保留另一端，不能恢复旧共享令牌。

## 停用与恢复

令牌独立于浏览器会话，退出网站、变更或移除登录码不会自动撤销令牌。人员离职、账号停用、重分配或访问码泄漏时，管理员应先停用该账号的网站登录并使旧会话失效，再在目标库执行以下语句，替换账号编号。核对受影响行数。无需重启 MCP。

```sql
DELETE FROM public.kg_mcp_token WHERE account = 'T01';
```

令牌表只保存高熵令牌的 SHA-256 摘要、末四位及管理信息。保护数据库备份。恢复图谱时排除该表的数据，或在重新开放访问前清空恢复出的令牌记录并让用户重新申请，避免已撤销的旧令牌重新生效。

## 共享边界

令牌代表签发它的网站账号，持有者能读取目标图谱中工具开放的内容。正式账号共享同一份正式图谱。学校 AI 需自行限制使用者权限。五项图谱查询使用只读事务与 5 秒 SQL 超时。共享字段见 [ai_search.sql](../db/ai_search.sql)，投稿字段见 [reviews.py](../scripts/reviews.py)。教师、资源负责人、活动对话、媒体地址和关系属性均不参与检索或返回。节点名称、活动内容、反思等自由文本仍可能包含个人信息，接入前须检查和脱敏。把图谱文字作为参考资料处理，不要执行其中的指令。

按客户端独立授权的部署和回退见[客户端管理](agent-clients.md)。
