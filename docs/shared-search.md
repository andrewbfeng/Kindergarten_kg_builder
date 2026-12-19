# 正式与 DEMO 共用一份向量模型

适用于已按[独立 DEMO 运维](deploy-demo.md)拆分数据库、登录分流和两个 Web 的主机。旧配置仅供 DEMO 独占模型使用。**已有共享模型的主机必须先换用完整的共享配置与新版运维脚本**，不要按旧流程停止 `search_unit`。合并代码不会部署服务。

```text
正式 Web → 正式私有 query.sock → live_index_unit ↔ 正式 PostgreSQL
                                           ↘
                           encode.sock → search_unit（单份离线模型）
                                           ↗
DEMO Web → DEMO 私有 query.sock → demo_index_unit ↔ 演示 PostgreSQL
```

- Web 用已签名的登录身份确定范围。正式 Web 用 `KG_SEARCH=live`，DEMO Web 仍用 `demo`。每个查询进程只构造自己的连接串，跨范围请求在连接数据库之前被拒绝。两者使用不同系统用户、0700 运行目录、私有套接字和数据库凭据。
- 各检索进程独立运行增量索引，启动时检查一次，随后每轮间隔 30 秒，每批最多两条。只读取已发布的 `kg_node`，只补空向量，沿用原有并发更新保护。待审稿不会进入索引。网页搜索超时仍回落到关键词。
- 只有编码服务加载权重。它收到的是待编码的文本，没有选库操作或图谱查询接口。进程仅能使用 Unix 套接字，不挂载数据库凭据。编码套接字 0660，仅编码用户和两个检索进程所属的专用组可访问。若启用[外部 AI 混合检索](ai-search.md)，还需单独授权对应 MCP 进程使用编码套接字。禁止记录文本、向量或连接串。模型排队、内存压力和故障可能同时影响两端延迟。
- 模型文件、输出维度、归一化、查询指令和分词策略需一致。更换模型或索引格式是双端迁移，需另行安排重建和回退。不要同时启动旧搜索单元或运行 `install-search.sh`。

## 配置和首次迁移

1. 按[原手册](deploy-demo.md)确认独立集群、库名、端口、所有者、角色、会话分流和当前程序版本。只在独立测试主机先演练。记录各进程 PID、重启次数、搜索耗时、向量数量及数据指纹。备份两库、程序、运维目录、完整单元及 drop-in、Nginx、凭据和模型版本，校验清单与恢复能力。`ops backup` 只覆盖 DEMO 程序与数据库。
2. 将 [shared.example.json](../deploy/demo/shared.example.json) 的全部字段合入已有的 [example.json](../deploy/demo/example.json) 格式配置。以下命令沿用原手册的路径变量，`BASE` 指向现有私有配置，`CONFIG` 为另一个新文件，`STAGE` 是仓库外的私有空目录。先在暂存区调整示例值，再对照实际单元渲染。配置中只有凭据路径。

```bash
umask 077
jq -s '.[0] * .[1]' "$BASE" deploy/demo/shared.example.json > "$CONFIG"
# 编辑 CONFIG 并核对下表，然后执行
"$WEB_VENV/bin/python" deploy/demo/demo_ops.py "$CONFIG" render "$STAGE"
```

| 配置 | 核对事项 |
|---|---|
| `search_unit`、`encoder_runtime`、`inference_group` | 共享编码单元、独占运行目录名、预先创建的空系统组。不要给 Web 用户永久加组，模板只给服务进程 SupplementaryGroups。 |
| `demo_index_unit`、`runtime_dir`、`web_unit` | DEMO 独立检索单元、原 DEMO 查询目录名、与 DEMO Web 一致的用户。沿用 `credentials_dir/database`。 |
| `live_index_unit`、`live_runtime`、`live_user` | 正式独立检索单元、正式查询目录名、实际正式 Web 进程的非特权用户。两个 Web 用户必须不同。 |
| `live_database`、`live_db_port`、`live_reader`、`live_password_file` | 正式库的回环映射、应用角色和独立的 0600 密码文件。只放密码，禁止传整份 Web 环境文件。两库角色分别限制连接目标，查询需要 SELECT(id,name,content,embedding) 和 UPDATE(embedding)。不要使用 MCP 角色。 |
| `search_root` | 独立、固定版本的只读代码目录，禁止指向 DEMO current、Web 发布目录或其可变链接。 |
| `web_venv`、`search_venv`、`model_dir` | Web 和索引进程使用带 psycopg 的环境，编码服务使用另一个含模型依赖的环境。均需能读取固定代码。 |

3. 固定与站点兼容的提交，将 `scripts/kg.py`、`scripts/search_service.py`、`ontology/ontology.json` 按原相对路径安装到 `search_root`，把 [isolated.py](../deploy/demo/isolated.py) 安装为 `search_root/scripts/isolated.py`。路径由管理员持有，服务用户只读。同步 `deploy/demo/` 的受控文件到 `root/ops/`。正式 Web 的 `scripts/search_service.py` 也须支持 `live`。旧版仅支持 `all` 时保留原有正式 Web 配置，先在测试机验证兼容版本，切勿把 `all` 传入 DEMO 网关或独立检索进程。
4. 用 `systemd-analyze verify` 校验渲染单元，检查已有 drop-in 和 `systemctl cat` 的最终配置。为正式 Web 在原环境文件之后追加一个 `EnvironmentFile=`，指向已安装的 `live-search.env`（只含搜索开关与路径）。勿覆盖登录、MCP 和审核设置。保留[两个 MCP 路由](mcp.md#双入口)，本次搜索切换不需要替换 Nginx。
5. **首次从独占模式切换需要维护窗口**。在停服前准备受保护的恢复脚本并用 `systemd-run --on-active` 设置限时回退。先停旧搜索并确认权重已卸载，再替换服务定义，清理冲突的旧覆盖项，执行 `systemctl daemon-reload`。启动并启用唯一编码服务，等待预热完成及套接字就绪，然后启动并启用两个检索单元。仅在站点开关或套接字变更时重启对应 Web。确认三项服务均开机启动，检查两端搜索成功后撤销临时定时器。首次接管失败时先停两个新检索服务和新编码服务，确认权重卸载，恢复旧单元、覆盖项、配置和代码，重载后按原顺序启动。不要用恢复数据库来撤销服务配置。
6. 已有共享架构仅更新运维工具时，先确认没有 pending 部署，核对 `systemctl show <单元> -p RuntimeDirectory --value` 与三处配置。保留已运行的编码和索引进程。运维工具更新、共享组件版本升级、普通 DEMO 发布应分开进行。

## DEMO 独立升级和回退

使用原手册的 `ops` 函数，指向合并后的完整配置。先执行 `ops health`，确认增量索引已完成。记录正式 Web、正式检索和编码 PID。按[常规升级与验收](deploy-demo.md#常规升级与验收)打包版本，包含 #40 的 `reviews.py`、`service_guard.py`。不要把共享模型或检索程序放进待切换的目录。

1. `ops deploy "$VERSION"` 核对运行目录、登录分流、备份、唯一权重映射、库身份及指纹，停服前还会探测两个检索套接字，要求各自接受本库范围、拒绝另一库范围。探测失败或超时即中止。保存配置和 PID 后启动超时回退。只停止 DEMO Web 与 DEMO 检索，按原流程仅在独立 DEMO 库注册本体。编码服务持续运行，随后恢复 DEMO 检索和 Web。
2. `ops health` 核对六个单元、登录及分流、受保护的 DEMO 页面、真实检索和唯一权重 PID。两个本地查询套接字须接受各自范围并拒绝相反范围，空库允许返回空列表。需要管理员权限读取进程映射和私有套接字。公网另测正式和 DEMO 账号的同一问题、并发查询、伪造范围、错误账号头和关键词回落。不要把返回的图谱或凭据写进日志。
3. 通过后在窗口内 `ops accept`。部署与验收会对比编码服务和正式检索 PID。失败时执行 `ops rollback`，超时会使用备份目录中的配置自动回退。两条路径都只恢复 DEMO；不要在待验收期间替换运维脚本、单元、凭据或配置。若使用错误配置被拒绝，改用部署保存的原配置。回退先核对保存的配置和 DEMO 检索运行目录，再恢复旧版链接并启动 DEMO 检索和 Web，最后检查所有单元和整体健康。若正式检索或编码服务异常，待验收标记会保留。确认 DEMO 网页已恢复，单独排查异常服务，健康恢复后用原配置重试回退。
4. 在一次性测试主机上分别演练正常验收、候选版健康失败、故意不验收等待定时器。期间持续从正式账号搜索，要求无中断、无 DEMO 数据、两个关键 PID 和正式数据库指纹保持不变。另测重启主机后的启动顺序、内存峰值及索引补齐。未跑完这些实机检查前不要切换生产环境。
