# 自研 Agent 的只读 HTTP 接口

由学校应用调用，密钥保存在应用端。与 MCP 复用同一套 Bearer 身份、受控知识投影、查询服务、连接池和并发上限。不会额外加载模型。HTTP 首版不支持投稿、管理令牌、审批或发布。优先使用独立的 knowledge:read 令牌。旧账号令牌仍可查询。

## 接入

按 [OpenAPI 3.1 契约](openapi.json) 以 HTTPS POST 发送 JSON 对象，使用 Authorization 请求头携带 Bearer。禁止将令牌放进模型、提示词、URL、前端或日志。拒绝带 Cookie 或 Origin 的浏览器请求。无跨域接入。不要向模型开放自行设定地址、工具名或账号范围的能力。

| /api/v1/knowledge/ 下的操作 | 示例请求 | 返回内容 |
|---|---|---|
| search | `{"query":"午睡","label":"Case"}` | nodes、mode、fallback |
| node | `{"node_id":"cs-nap"}` | 单个可见节点和获准属性 |
| related | `{"node_id":"cs-nap","page_size":2}` | edges |
| context | `{"topic":"春游","age_group":"中班","prefer_community_resources":true}` | 案例、资源、依据、关系、来源、版本、截断标记及降级状态 |

示例 ID 仅用于测试。search 和 related 的 limit 限定排序后的候选总数（默认 10，最大 20）。page_size 和 offset 在该结果集内分页。下一页原样沿用其余参数，并传响应头 X-Next-Offset，末页省略。并发变更时按 ID 核对。context 一次最多 5 个案例，不分页。保留引用原值，keyword 表示语义检索降级，空结果不构成事实依据。

请求体上限 16 KiB，查询处理限时 12 秒。认证另受数据库超时限制。应用设置独立超时。400 为无效参数，401 检查令牌或过期，403 检查调用来源、范围，404 可能是节点未共享或入口未开放，413/415 检查大小和格式。503 参考 Retry-After 有界退避。反向代理也可能返回 429 或非 JSON 错误。

[Function Calling 示例](../examples/function_calling.py) 仅将 tool() 交给模型。应用把模型给出的函数名和 JSON 参数交给 dispatch()，验证后调用固定接口，并把获准的结果作为外部资料交回模型。安装 httpx、jsonschema，使用安全凭据注入 KG_API_TOKEN，设置 KG_API_URL 为管理员提供的完整 HTTPS 前缀（结尾 /api/v1/knowledge/）。从仓库根运行 `python examples/function_calling.py` 验证模拟工具调用。示例不需要模型密钥。契约变更时用 `python scripts/generate_openapi.py` 重新生成。

## DEMO 部署及回退

1. 先按[客户端授权](agent-clients.md)准备主机、备份与独立令牌。新模块 scripts/agent_api.py 必须随版本安装。更新依赖或打包策略时需人工建立基线。禁止在正式环境试验。
2. 仅给 DEMO MCP 设置 KG_AGENT_API=demo，要求 KG_AI_SEARCH 与 KG_MCP_SCOPE 均为 demo。默认关闭。继续沿用 KG_MCP_MAX_INFLIGHT（默认每进程 8）及原有单模型 socket。网站会话不可用于 API。
3. 现有 DEMO TLS 入口单独分流 `location ^~ /api/v1/knowledge/` 到 DEMO MCP 上游，保留 URI 和 Authorization。复用 MCP 的限流、并发、超时及请求体限制。避免转发到 Web、登录服务或正式上游。禁止请求体和鉴权头日志。只允许 POST，关闭代理缓存，使用可信证书。
4. 用固定合成测试图核对 MCP 与 API 的字段、引用、降级、未共享节点、失效令牌和跨库拒绝。隔离机再验证限流与超时，记录测试前后连接数、MemoryPeak、延迟和模型 PID。现场未实测时不得标为已验收。
5. 回退时先关闭该路由，移除开关并重启 DEMO MCP，验证 API 不能访问、原 MCP 正常。保留数据和现有撤销状态。
