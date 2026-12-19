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
