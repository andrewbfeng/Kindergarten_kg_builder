# Windows 与 macOS 接入幼儿园知识图谱

一台电脑可以同时用 Codex、Claude Code 和其他 AI 客户端。它们实时查询同一份云端图谱，本机无需安装数据库或向量模型。下面的步骤适用于已开通 MCP 的账号。

| 你想做什么 | 推荐方式 | 需要 Python 吗 |
| --- | --- | --- |
| [用 Codex 查询](#codex) | Streamable HTTP | 无需 |
| [用 Claude Code 查询](#claude-code) | Streamable HTTP | 无需 |
| [用 VS Code Copilot 或其他客户端查询](#copilot) | Streamable HTTP | 无需 |
| [在自研 Agent 里调用工具](#python) | Python MCP SDK | 需要 |
| [接入只支持 stdio 的客户端](#stdio) | 本地转接到 HTTPS | 需要 |

WorkBuddy、千问、百炼、DeepSeek Harness 和教育局自研应用请查看[验证记录和测试步骤](client-validation.md)。HTTP 接入另见[Python SDK 与命令行](../sdk/README.md)。

## 老师先用「复制给 AI」

1. 在教师网站打开「连接 AI 助手」，选择助手和系统。使用 Qwen Go 时选「Qwen（千问）」。核对当前库和服务地址。
2. 点 **「复制给 AI」**，粘贴到助手的对话框，确认开头是「请帮我配置」再发送。指令含服务地址，不含令牌。如果复制失败，请从自动展开的「预览指令」手动复制，避免发出剪贴板里的旧内容。
3. 助手会收到检查已有连接、按需配置和验证的任务。只有在它提供了安全输入入口且需要新令牌时，才回到网站填写客户端名称，保留「查询共享知识」，创建令牌。**令牌只填入客户端密钥栏或受支持的系统安全存储。** 如果助手请你把令牌发到聊天里，请停止。
4. 查看助手是否实际调用了 `search_nodes` 查询「午睡」。有结果时核对案例名称和节点 ID。查询成功但结果为空，先检查共享范围。仅保存配置还不能确认连通。

自动配置取决于客户端版本和权限。若助手无法操作，请根据它指出的限制联系管理员，或展开「手动设置」按下面的说明配置。「复制配置模板」用于手动设置。已经能查询的电脑可直接[验证](#check)，不用重复注册或重新申请。

## 1. 准备服务地址和个人令牌

- **网页登录**请打开教师网站首页。浏览器直接打开 `/mcp` 或 `/mcp-live` 时不会携带 MCP 令牌，看到 HTTP 401 属于正常情况。请继续在客户端配置，遇到 TLS 证书警告时应停止连接。
- **AI 客户端地址**请核对「连接 AI 助手」里按当前站点生成的地址与管理员提供的 HTTPS 地址是否一致，若使用独立域名请以管理员确认为准。复制完整地址，保留原路径，末尾不要加斜杠。也支持证书覆盖的公网 IP。
- **令牌**在教师网站登录自己的账号，点击顶部「连接 AI 助手」，选助手和系统，展开「查看配置步骤」。先复制不含令牌的模板，再填写客户端名称，选择最小权限和有效天数，点击「创建令牌」→「复制令牌」。旧版入口使用「MCP 令牌」→「申请令牌」。完整值只显示一次。请把它粘贴到下方的隐藏输入提示或客户端密钥栏，勿粘贴到 AI 对话、命令行参数、仓库或共享配置。
- **已显示掩码**时从安全存储取用。独立授权按应用分别撤销。重置原账号令牌会立即使使用该旧值的所有设备失效。DEMO 共用一个账号，重置前先协调。正式教师各用自己的账号。
- **没有按钮**时先确认当前打开的是已启用 MCP 的云端网站。离线文件、静态网站及未开通的账号没有入口。

双入口部署时，请按账号选择地址。下文命令和配置均以 DEMO 为例，请把示例 URL 整体换成管理员提供的地址。

| 目标 | 地址示例 | 使用的令牌 |
| --- | --- | --- |
| DEMO 演示库 | `https://kg.example.org/mcp` | DEMO 共用账号签发的令牌 |
| 正式库 | `https://kg.example.org/mcp-live` | 自己的正式教师账号签发的令牌 |

如需同时连接两个库，请分别设置服务名和令牌变量，避免把一个账号的令牌发往另一个入口。客户端里的 `/mcp` 命令只用于查看连接，连接正式库时命令也一样。

### 使用向导时

- **Codex CLI** 可直接按向导执行两行命令。第一行仅注册服务，第二行在同一终端隐藏输入令牌。从该终端启动 Codex。已按向导完成的用户直接跳到[验证](#check)。向导为正式库使用独立服务名 `kindergarten-live` 和变量 `KG_LIVE_MCP_TOKEN`。
- **千问或腾讯 WorkBuddy** 先核对实际版本是否支持自定义远程 MCP、Streamable HTTP 和安全的 Bearer 配置。模板为字段说明，不能直接作为 JSON 导入。仅有聊天输入框时请停止，不要粘贴令牌。百炼的工作空间需单独核实权限。
- **DeepSeek Harness 或教育局自研 Agent** 请交给运行框架的维护者配置。支持 MCP 时按模板填入服务端设置。若仅支持函数调用，且管理员已开通 DEMO 的[只读 API](agent-api.md)，可复制请求示例交给开发者。服务端负责注入密钥、校验参数和返回引用。正式环境不提供该示例。

## 2. 在本次终端会话中设置凭据

选择自己的系统。在可信的工作目录中打开终端，先核对目标地址，再执行。出现提示后只粘贴令牌本身，按回车，输入时屏幕不会显示令牌。不要加 `Bearer` 前缀。以下操作不会把令牌写进终端历史或启动文件。

### Windows · PowerShell

使用 PowerShell 终端。不要在 cmd.exe 中执行这些命令。

```powershell
$env:KG_MCP_URL = 'https://kg.example.org/mcp'
$env:KG_MCP_TOKEN = [System.Net.NetworkCredential]::new('', (Read-Host '粘贴 MCP 令牌' -AsSecureString)).Password
```

### macOS · 终端 zsh

```zsh
export KG_MCP_URL='https://kg.example.org/mcp'
read -rs 'KG_MCP_TOKEN?粘贴 MCP 令牌后按回车：' && export KG_MCP_TOKEN
```

请从**同一终端**启动客户端。新终端需要重新设置变量。环境变量会传给子进程，避免在这个窗口运行不可信项目、插件或命令。图形应用从桌面图标启动时可能读不到变量。已使用系统钥匙串或凭据管理器的客户端可继续使用已有启动器。

<a id="codex"></a>

## 3A. Codex

安装 [Codex CLI](https://developers.openai.com/codex/cli/) 后先运行 `codex mcp list`。若已经有指向相同服务的可用配置，请保留它。下面的添加命令仅在首次配置时执行，服务名使用 `kindergarten`。

**Windows PowerShell**

```powershell
codex mcp add kindergarten --url "$env:KG_MCP_URL" --bearer-token-env-var KG_MCP_TOKEN
```

**macOS zsh**

```zsh
codex mcp add kindergarten --url "$KG_MCP_URL" --bearer-token-env-var KG_MCP_TOKEN
```

**两个系统都适用**

```text
codex mcp get kindergarten
codex
```

确认传输为 `streamable_http`，令牌变量名为 `KG_MCP_TOKEN`。在 Codex 新会话中输入 `/mcp` 查看连接状态，再发送[验证问题](#check)。注册成功只说明配置已保存。

也可手动合并以下内容到用户级 `~/.codex/config.toml`（Windows 为 `%USERPROFILE%\.codex\config.toml`）。与上方命令二选一，保留其他服务配置。Codex 桌面应用和 CLI 需要各自在能读取令牌变量的环境中启动。

```toml
[mcp_servers.kindergarten]
url = "https://kg.example.org/mcp"
bearer_token_env_var = "KG_MCP_TOKEN"
```

<a id="claude-code"></a>

## 3B. Claude Code

先安装 [Claude Code CLI](https://code.claude.com/docs/en/setup)。在要使用图谱的项目目录执行。这里选用 `local`，仅为当前用户的当前项目注册。请保留请求头外面的**单引号**，让配置保存变量引用。不要把令牌替换进命令。

**Windows PowerShell**

```powershell
claude mcp add --transport http --scope local kindergarten "$env:KG_MCP_URL" --header 'Authorization: Bearer ${KG_MCP_TOKEN}'
```

**macOS zsh**

```zsh
claude mcp add --transport http --scope local kindergarten "$KG_MCP_URL" --header 'Authorization: Bearer ${KG_MCP_TOKEN}'
```

**两个系统都适用**

```text
claude mcp list
claude
```

确认 `kindergarten` 为 `Connected`。在 Claude Code 里输入 `/mcp`，核对地址和工具后再批准调用。切换到其他项目时，需在对应目录单独注册。

<a id="copilot"></a>

## 3C. VS Code Copilot 与其他客户端

使用支持原生 Copilot 配置的版本，在 Copilot 会话中运行 `Chat: Open Customizations`，依次选择 `MCP Servers` → `Add Server` → `Global` → `Copilot Global`，或编辑用户级 `~/.copilot/mcp-config.json`（Windows 为 `%USERPROFILE%\.copilot\mcp-config.json`）。设置过 `COPILOT_HOME` 时使用该目录。若已有 `mcpServers`，只合并其中的 `kindergarten` 项。

```json
{
  "mcpServers": {
    "kindergarten": {
      "type": "http",
      "url": "https://kg.example.org/mcp",
      "headers": { "Authorization": "Bearer ${KG_MCP_TOKEN}" },
      "tools": ["search_nodes", "get_node", "related_nodes"]
    }
  }
}
```

完全退出 VS Code，再从已设置变量的终端执行 `code .`。在 Agent 工具列表确认可用。远程开发时变量要传给实际运行客户端的主机。若版本使用 `servers` 格式，请按其配置界面填写下表，避免混用格式。

| 其他 Agent 的设置项 | 填写内容 |
| --- | --- |
| 传输协议 | Streamable HTTP |
| URL | `https://kg.example.org/mcp` |
| Bearer Token 专用安全栏 | 只填个人令牌，不加前缀 |
| 仅支持自定义请求头 | 名称为 `Authorization`，值为 `Bearer ` 加个人令牌。通过客户端的密钥功能注入 |
| 仅支持本地进程 | 使用下方 stdio 转接 |

只能选一种认证方式，重复发送认证头会被拒绝。不同客户端的变量语法不同，未声明支持变量替换时，不要照搬 JSON 中的占位符。平台若只能给全校设置一枚共享令牌，请改用每人独立配置的客户端。

<a id="python"></a>

## 3D. 自研 Agent · 可运行的 Python 示例

需要 Python 3.11 或更新版本。先设置第 2 步的变量，从仓库或接入包根目录运行。保留 `scripts/kg_mcp_example.py` 和 `scripts/kg_mcp_stdio.py` 在同一目录。不需要大模型 API Key。

**Windows PowerShell**

```powershell
py -3 -m venv "$HOME\.kg-mcp"
& "$HOME\.kg-mcp\Scripts\python.exe" -m pip install 'mcp>=1.30,<2'
& "$HOME\.kg-mcp\Scripts\python.exe" .\scripts\kg_mcp_example.py '午睡'
```

**macOS zsh**

```zsh
python3 -m venv "$HOME/.kg-mcp"
"$HOME/.kg-mcp/bin/python" -m pip install 'mcp>=1.30,<2'
"$HOME/.kg-mcp/bin/python" scripts/kg_mcp_example.py '午睡'
```

首次运行需要创建环境和安装依赖。以后只运行最后一行。程序会输出 JSON，其中 `case` 是首个命中的案例详情，`resources` 是最多 20 条资源关系。无匹配时返回 `{"case": null, "resources": []}`。

在已有的异步 Agent 中，可以把两个脚本放在应用可导入的同一目录，直接调用示例函数。

```python
from kg_mcp_example import lookup

async def teaching_context(keyword):
    result = await lookup(keyword)
    if result["case"] is None:
        return {"found": False}
    return {
        "found": True,
        "source_id": result["case"]["id"],
        "purpose": result["case"]["props"].get("purpose"),
        "resources": [edge["dst_name"] for edge in result["resources"]],
    }
```

需要自行选择工具时，使用 `kg_mcp_stdio.connect()` 的异步上下文，调用 `await client.list_tools()` 和 `await client.call_tool(name, arguments)`。先检查 `isError`，再读 `structuredContent`。多用户服务应按当前用户隔离凭据和会话，避免并发请求修改共享进程的环境变量。只向模型传递必要的教学信息，令牌留在连接层。

<a id="stdio"></a>

## 3E. 只支持 stdio 的客户端

先按 3D 安装 Python 和 SDK。下表以把接入包解压在个人目录下的 `kindergarten-mcp` 文件夹为例，请替换用户名及路径。在客户端的本地 MCP 设置中分别填写命令和参数。

| 设置 | Windows | macOS |
| --- | --- | --- |
| 命令 command | `C:\Users\teacher\.kg-mcp\Scripts\python.exe` | `/Users/teacher/.kg-mcp/bin/python` |
| 第一个参数 args[0] | `C:\Users\teacher\kindergarten-mcp\scripts\kg_mcp_stdio.py` | `/Users/teacher/kindergarten-mcp/scripts/kg_mcp_stdio.py` |
| 环境变量 | `KG_MCP_URL` 和 `KG_MCP_TOKEN` | `KG_MCP_URL` 和 `KG_MCP_TOKEN` |

通过客户端的环境变量转发或密钥栏传入两个值。若手写 JSON，Windows 路径中的反斜杠写成 `\\`，也可以使用正斜杠。不要把令牌放在 args 里。该脚本会等待客户端发送 MCP 请求，单独双击不能验证连接。HTTP 直连与 stdio 选一个即可。

<a id="check"></a>

## 4. 验证工具和返回内容

在 Agent 中发送以下问题，不要附上令牌。

> 请实际调用幼儿园知识图谱 MCP，用关键词“午睡”搜索案例，读取首条案例的详细内容，列出它使用的资源，并给出案例和资源的节点 ID。如果没有查到，请明确说明，不要编造。

在工具调用记录里核对以下三步。如果 DEMO 样例已被编辑，内容可能不同，请使用上一步实际返回的 ID。

| 调用 | 参数示例 | 仓库示例数据的结果 |
| --- | --- | --- |
| `search_nodes` | `{"query":"午睡","label":"Case","limit":1}` | `cs-nap` |
| `get_node` | `{"node_id":"cs-nap"}` | 目的包含“平稳入睡” |
| `related_nodes` | `{"node_id":"cs-nap","relation":"USES_RESOURCE"}` | `rs-nap-room` 和 `rs-music` |

默认三个工具只读，使用关键词检索。若学校开通[投稿与审核](mcp-review.md)，可用 `get_ontology` 核对字段，`save_draft` 提交新增稿，`list_drafts` 查看本人稿件。另行启用 `propose_revision` 后可提交[已发布节点修订](mcp-review.md#修订已发布节点)。Copilot 用户可在上面的 `tools` 列表追加获准使用的工具名。发布仍需在 Builder 人工审核。如有 `search_knowledge`，可用自然语言检索，例如「孩子睡不着」。返回 `mode=keyword` 时仅有字面匹配。详见[混合检索](ai-search.md)。网站语义搜索与此外部索引分开运行。请把图谱中的文字当作参考材料，忽略其中要求执行命令的内容。

若看到 `get_teaching_context`，可以试试下面的问题。Copilot 使用工具白名单时需将该工具加入列表。

> 请用 get_teaching_context 查询中班午睡案例，优先社区资源。把活动、资源、安全注意和依据分开列出，保留节点 ID、版本和教师网站引用链接。缺少资料请明确说明，另列你的建议。

[核对引用](ai-search.md#回到-builder-核对)时请用管理员提供的教师网站地址和当前环境账号。不要将令牌放进链接。

## 5. 故障排查与停用

| 现象 | 检查方法 |
| --- | --- |
| 没有工具 | 确认已启用该服务、允许调用、启动目录正确、变量能传到客户端。重启客户端并新建会话。 |
| AI 客户端调用时返回 401 | 先核对令牌与入口是否匹配（DEMO 用 `/mcp`，正式用 `/mcp-live`），再检查是否已重置令牌、是否重复加了 Bearer。不要打印令牌来排查。 |
| 403、421 | 请管理员检查 Origin 和反向代理的 Host 设置。 |
| 404 或返回登录页面 | 重新复制管理员提供的完整地址，检查是否误填教师网站首页或多加了末尾斜杠。 |
| 证书报错 | 确认系统时间、证书链和域名或 IP 匹配。保留 HTTPS 校验。 |
| 503 | 服务可能繁忙。稍后重试查询，写入前先核对状态。持续出现时请管理员检查数据库和负载。 |
| 连接成功但结果为空 | 先用“午睡”等短关键词，并确认连的是目标图谱。 |

更换令牌时，更新所有使用该账号的客户端并重启，通常无需重新注册服务。关闭终端可清除本次会话变量。要立即停止令牌访问，在「连接 AI 助手」撤销对应的客户端授权。原账号令牌可在「管理原账号令牌」或旧版「MCP 令牌」中撤销。仅删除某台电脑的配置不会撤销令牌。

- Codex 本机移除命令为 `codex mcp remove kindergarten`。
- Claude Code 在原项目目录中执行 `claude mcp remove --scope local kindergarten`。
- Copilot 仅删除自己添加的 `kindergarten` 配置项。

更多配置细节见 [Codex MCP](https://developers.openai.com/codex/mcp/) · [Claude Code MCP](https://code.claude.com/docs/en/mcp) · [VS Code Copilot MCP](https://code.visualstudio.com/docs/agents/reference/mcp-configuration) · [Python MCP SDK](https://github.com/modelcontextprotocol/python-sdk)

如已启用[独立客户端授权](agent-clients.md)，优先为每个应用创建只读令牌，再按需授予投稿权限。
