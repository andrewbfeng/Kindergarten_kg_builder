# 学校 AI 接入云端知识图谱

学校 AI 可直接访问云端 MCP 服务，也可以启动一个本地 stdio 转接进程。两条路径都实时查询同一份云端图谱。老师电脑无需安装 PostgreSQL、下载图谱或加载向量模型。断网时无法查询。

```text
学校 AI（Streamable HTTP） ────────────┐
                                    ├─ HTTPS /mcp ─ 云端 MCP 服务 ─ 指定的 PostgreSQL 库
学校 AI（stdio） ─ 本地 Python 转接程序 ─┘
```

首次接入请管理员先完成下方的[云端配置](#云端配置)，再通过安全渠道交付 HTTPS 地址和专用令牌。示例域名和路径需要替换。合并代码不会自动开通服务。

## 方式一 · 直接连接 HTTPS

在支持自定义请求头的学校 AI 后台新增 MCP 服务。

| 设置 | 填写内容 |
| --- | --- |
| 传输 | Streamable HTTP |
| 服务地址 | `https://kg.example.org/mcp`，末尾无斜杠 |
| 认证 | 在 Bearer Token 栏中只填令牌。若后台只支持自定义 Header，填 `Authorization: Bearer <专用令牌>` |
| 连接位置 | 由学校 AI 后端发起，避免向浏览器暴露令牌 |

此服务使用静态令牌和无状态 JSON 响应。仅支持旧版 SSE 或要求 OAuth 登录的客户端可改用下面的 stdio 方式（如支持）。

## 方式二 · 本地 stdio 转接

在运行 AI 客户端的机器上放置 [kg_mcp_stdio.py](../scripts/kg_mcp_stdio.py)。仅需 Python 3.11+ 和 MCP SDK。以下示例使用 macOS 或 Linux，Windows 对应解释器在 `Scripts/python.exe`。

```bash
python3 -m venv ~/.kg-mcp
~/.kg-mcp/bin/python -m pip install 'mcp>=1.30,<2'
```

将下列配置合入客户端。把两个绝对路径替换为本机实际位置。通过客户端的密钥管理功能或受保护的进程环境注入 `KG_MCP_TOKEN`。示例假定客户端会把该变量传给子进程，若客户端过滤环境变量，请在其安全配置中显式传递。不要把令牌写进启动参数、URL 或共享配置文件。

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

选择含仓库示例数据的 DEMO 实例，在客户端刷新工具列表并依次调用。

| 工具 | 参数示例 | 预期结果 |
| --- | --- | --- |
| `search_nodes` | `{"query":"午睡","label":"Case","limit":5}` | `nodes` 中包含 `cs-nap`，返回 ID、名称、类型和子类型 |
| `get_node` | `{"node_id":"cs-nap"}` | `props.purpose` 包含“平稳入睡” |
| `related_nodes` | `{"node_id":"cs-nap","relation":"USES_RESOURCE"}` | `edges` 列出午睡室和音乐资源，方向为 `src` 到 `dst` |

也可以问学校 AI “请用知识图谱查找午睡案例，列出使用的资源，附上节点 ID 作为依据”。核对实际工具调用和返回的 ID，避免只看模型生成的回答。

- 检索按名称和允许共享的属性值做不区分大小写的字面匹配，名称匹配优先。首版只提供关键词检索。可省略 `label` 和 `relation`，具体取值见[本体](ontology.md)。关联查询同时查找入边和出边。
- 文本参数限 1–200 个字符，`limit` 默认 10，范围 1–20。无匹配时列表为空，详情 ID 不存在时返回工具错误。
- 未提供或错用令牌应收到 HTTP 401。HTTP 403 可检查客户端是否发出了非本机 Origin，421 可检查反向代理的 Host。证书异常请核对域名、信任链与系统时间，保留 TLS 校验。

## 云端配置

1. 先选定一份获准共享的图谱。正式和 DEMO 需要独立的进程、数据库角色、端口、入口和令牌。首轮联调建议使用 DEMO。每个实例只读取 `KG_MCP_DSN` 指向的库，客户端没有选库参数。云端无需打开公网数据库端口。
2. 在目标库创建专用登录角色，通过安全渠道设置其密码。以下示例由数据库管理员在目标库执行，替换库名。复核角色没有继承其他读写权限，且只能连接预定数据库。

```sql
CREATE ROLE kg_mcp_reader LOGIN;
ALTER ROLE kg_mcp_reader SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE kg_demo TO kg_mcp_reader;
GRANT USAGE ON SCHEMA public TO kg_mcp_reader;
GRANT SELECT (id, name, label, subtype, props) ON public.kg_node TO kg_mcp_reader;
GRANT SELECT (src, src_name, src_label, type, dst, dst_name, dst_label)
    ON public.kg_triple TO kg_mcp_reader;
```

3. 在云主机仓库根目录准备独立虚拟环境。由服务管理器注入下表的私有环境变量，使用非特权账户运行启动命令。使用环境文件时保存在仓库外，权限设为 0600。

| 仅云端服务配置 | 说明 |
| --- | --- |
| `KG_MCP_DSN` | 必须显式指定数据库，例如 `host=127.0.0.1 port=15432 dbname=kg_demo user=kg_mcp_reader`，使用受保护的 PostgreSQL 密码文件或凭据管理器提供密码 |
| `KG_MCP_TOKEN` | 单独生成 32 字节随机数，例如在密钥管理流程中使用 Python `secrets.token_urlsafe(32)`。仅允许 32–128 个英文字母、数字、下划线和短横线 |

```bash
python3 -m venv /opt/kg-mcp/venv
/opt/kg-mcp/venv/bin/python -m pip install -r requirements-mcp.txt
/opt/kg-mcp/venv/bin/python -m uvicorn kg_mcp:create_app --factory --app-dir scripts \
  --host 127.0.0.1 --port 18769 --no-access-log
```

4. 用可信 HTTPS 证书和 Nginx 转发到回环端口。建议使用学校专用域名并限制来源网络。以下配置放到对应的 HTTPS server 中，保留 SDK 的 Host 和 Origin 检查。若共用教师网站域名，独立维护这个精确匹配的 location，升级网站模板时确认它仍在生效。运行 `nginx -t` 成功后再重载。

```nginx
location = /mcp {
    client_max_body_size 16k;
    proxy_pass http://127.0.0.1:18769;
    proxy_set_header Host 127.0.0.1:18769;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header Cookie "";
    proxy_buffering off;
}
```

5. 按上方用例验收。撤销访问时停用入口或替换云端令牌并重启服务，验证旧令牌返回 401，再向获准的客户端发放新令牌。

## 共享边界

令牌代表整个接入系统，持有者能读取目标图谱中工具开放的内容。学校 AI 需自行限制使用者权限。三个工具只读，查询设置了只读事务与 5 秒 SQL 超时。字段清单见 [kg_mcp.py](../scripts/kg_mcp.py)。教师、资源负责人、活动对话、媒体地址和关系属性均不参与检索或返回。节点名称、活动内容、反思等自由文本仍可能包含个人信息，接入前须检查和脱敏。把图谱文字作为参考资料处理，不要执行其中的指令。
