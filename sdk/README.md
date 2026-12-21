# 园本知识 Python SDK 与命令行

适用于 Python 3.11+ 和[只读 API v1](../docs/agent-api.md)。从审核过的仓库版本安装。需要管理员提供 API 的 HTTPS 地址以及独立的只读令牌。API 路径与 MCP 不同。不要复用模型服务的 API Key。不要在命令参数、聊天窗口、源码或截图中填写凭据。

## Windows PowerShell

从仓库根目录运行。示例使用虚拟环境中的解释器，无需改变执行策略。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install .\sdk
$env:KG_API_URL = 'https://kg.example.org/api/v1/knowledge/'
$env:KG_API_TOKEN = [System.Net.NetworkCredential]::new('', (Read-Host '粘贴只读令牌' -AsSecureString)).Password
.\.venv\Scripts\kg-agent.exe search '午睡' --label Case --page-size 2
.\.venv\Scripts\kg-agent.exe context '春游' --age-group 中班 --prefer-community-resources
Remove-Item Env:KG_API_TOKEN
```

## macOS zsh

```sh
python3 -m venv .venv
.venv/bin/python -m pip install ./sdk
export KG_API_URL='https://kg.example.org/api/v1/knowledge/'
read -rs 'KG_API_TOKEN?粘贴只读令牌后按回车 ' && export KG_API_TOKEN
.venv/bin/kg-agent search '午睡' --label Case
.venv/bin/kg-agent node cs-nap
.venv/bin/kg-agent related cs-nap --relation USES_RESOURCE
unset KG_API_TOKEN
```

两端都请替换示例网址，保留末尾斜杠。ID 应来自当次查询。令牌只在当前受信终端短时使用，长期运行时由应用从安全存储注入。JSON 标准输出可能包含获准共享的教学内容，请勿写入公共日志。退出码 0 成功，2 参数或配置错误，3 未授权，4 未找到，5 繁忙，6 网络、证书或响应异常。出现证书错误应停止并联系管理员。

## Python 批量查询

使用安全渠道注入上述两个变量，在清理凭据前运行。客户端顺序分页，limit 限制一次查询的总数，最多 20。教学上下文最多 5 个案例，不分页。

```python
from kg_agent import Client, APIError

try:
    with Client(timeout=18) as api:
        hits = api.search("午睡", label="Case", limit=6, page_size=2)
        for item in hits["nodes"]:
            node = api.node(item["id"])
            links = api.related(item["id"])
        context = api.context("春游", age_group="中班", prefer_community_resources=True)
        citations = [(row["id"], row["version"], row["source"]) for row in context["cases"]]
except APIError as error:
    raise SystemExit(error.code) from None
```

只提供四项读取方法。默认每次网络操作超时 18 秒。503 最多重试两次，间隔 1、2 秒或遵从更长的 Retry-After。等待要求超过 10 秒时停止并返回繁忙。拒绝重定向，不自动重试其他错误。

升级前确认服务仍支持 v1，切换到已审核的新仓库版本，用同一解释器运行 `python -m pip install --upgrade ./sdk`。卸载用 `python -m pip uninstall kindergarten-kg-agent`，再到 Builder 撤销该客户端令牌。开发版在 Linux 上验证了安装、卸载和临时 HTTPS 服务，Windows 与 macOS 原生验证见[接入记录](../docs/client-validation.md)。

## 本地分批和恢复

适用于有 MCP 工具的 Python 宿主。模块只规划新增稿和读取进度，原有 REST 客户端仍为只读。沿用上面的安装方法，已有 SDK 需更新至包含 `submission` 模块的版本。分批与读取本机清单不需要 API 或 MCP 凭据。

```python
from kg_agent import submission

nodes = [{"id": "cs-rain", "label": "Case",
          "props": {"name": "雨的声音", "purpose": "辨别雨声"}}]
edges = []
batches = submission.plan("rain-lesson-01", nodes, edges)
manifest = submission.checkpoint(batches, scope="demo", profile="school-demo")
```

- 给每次新投稿指定唯一前缀，同一份原稿保留输入顺序、前缀、编码器和预算。每批 `arguments` 是完整预检及投稿参数，含正文，禁止写到公共日志。先做去重、脱敏及本体核对。
- 默认以带 JSON-RPC 封装的 UTF-8 请求估算，取预检和保存中较大值，按 12,288 字节预算装入整项。还会核对服务端图数据的大小。若宿主能提供实际编码器，传 `encode=encode_request, budget=16384`。编码器接受工具名和参数，纯本地返回最终请求体的 UTF-8 文本或字节，须包括元数据、转义和实际请求 ID 的开销。发送前复核最终大小。单项超预算会抛出含 ID 的异常，请核实编码或请老师调整，勿截断。
- 清单可用 JSON 存在受保护的本机目录。只含环境、非敏感连接别名、稿号、首次预期回执版本 1、结构、大小和审批依赖。首次提交的参数版本为 0。别名由宿主绑定到确定的库和账号，不用令牌、姓名或账号本身，不交给模型选择。不要把清单当作原稿备份。
- 跨批关系先等 `wait_for` 中的全部稿件通过审核。已有外部端点由服务端预检核实。用 `validate_draft` 逐批预检，向老师展示内容，得到明确确认后才由宿主调用一次 `save_draft`。任何变更都需重新预检和确认，已有节点修订另走 `propose_revision`。
- 也可在仓库根目录用 Python 3.11+ 直接运行 `python sdk/kg_agent/submission.py`，从标准输入读单个 UTF-8 JSON 对象，含 `prefix, nodes, edges, scope, profile` 以及可选 `budget`。标准输出仅为结构清单。勿把正文放进命令参数。

### 新会话只读恢复

在已连接的 Python MCP SDK 会话中使用。由宿主独立取得当前配置别名，不能从清单回填。无法确认是否原账号时停止，尤其注意 DEMO 共用身份。

```python
async def progress(session, manifest, current_profile):
    async def read(name, arguments):
        result = await session.call_tool(name, arguments)
        if result.isError:
            raise RuntimeError("工具调用失败")
        return result.structuredContent
    return await submission.recover(manifest, current_profile, read)
```

恢复只调用 `check_connection` 和 `list_drafts(summary_only=true)`。返回稿号到状态的映射。已通过、待审和驳回分别对应 `approved`、`pending` 和 `rejected`。依赖未完成为 `waiting`，版本或结构冲突为 `conflict`，未查到为 `unconfirmed`。任何状态都不会自动发起写入。清单不比较正文，修订过的稿件需要人工核对。遇到错误可将 HTTP 状态码或预检问题代码传给 `submission.guidance` 获取提示。参阅[中断处理](../docs/mcp-review.md#投稿中断后)。
