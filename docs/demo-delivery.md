# 腾讯云 DEMO 自动交付

仅适用于已按[共享搜索](shared-search.md)、[独立 DEMO](deploy-demo.md)、[共享授权](ai-access.md)和 [MCP](mcp.md) 完成部署的双库、单模型环境。正式服务继续人工发布。这里没有 SSH 入站部署、服务器上的 Actions runner 或 GitHub 部署密钥。

## 发布边界

- test.yml 仅在本仓库 main 推送、Python 和浏览器测试均成功后，在 GitHub 托管机生成 `kg-demo-<完整 SHA>`。内含单个 demo.tar 和包内 manifest.json，保留 30 天。构建来源证明由 GitHub 提供。应用版本仍由 Builder 定义，离线 Release 独立。PR 不产生可部署包。
- 保护 main 和工作流，限制直接推送，审查所有合入代码。允许更新的 Web、MCP 和 Builder 代码会接触 DEMO 服务凭据及数据。来源证明只能确认构建来源，代码仍需审核。数据库授权、服务隔离和不记录凭据的要求持续有效。
- 服务器按当前 main 的成功 push 运行下载，核对制品摘要、来源工作流、分支、完整提交、托管机、文件列表和逐项哈希。只前进到后代提交。当前已是该提交则 apply 跳过。若 CI 未完成、制品过期、验签失败或版本过时则停止，下一轮重查。不选旧包兜底。
- 仅自动切换 bundle.py 的 AUTO 列表。数据库、模型和检索代码、依赖、部署文件、工作流、本体等受保护路径的 Git 树摘要必须与本机可信基线相同。变更时停用定时器，按专项手册人工升级并重建可信基线。包中不会运行 init、安装依赖、执行迁移或替换运维程序。禁止自动签发令牌或授权共享。
- 切换会短暂停止 DEMO Web 和 MCP。保留旧程序和数据，图谱或共享状态有变化时验收失败，安排在低写入时段。持续监控备份盘容量、失败单元和证书有效期。备份可能含敏感数据，按园方策略加密、限权、留存。

## 分离代码和私有文件（首次迁移）

示例中 `WEB_ROOT=/srv/example-demo` 保留原有网关和运维文件。共享配置的 `root` 改为独立的 `ROOT=/srv/example-code`，只放 releases 和 current。不要覆盖原版配置。备份、凭据、索引、虚拟环境均在代码树之外。保留原 Web 的 PYTHONPATH 指向 WEB_ROOT/ops。不要用旧的 render 模板覆盖正在使用的单元。

两项 DEMO 单元均须使用独立非 root 身份，追加如下设置，实际路径必须与 settings.json 匹配。

```ini
[Service]
WorkingDirectory=/srv/example-code/current/scripts
ReadOnlyPaths=/srv/example-code
Environment=PYTHONDONTWRITEBYTECODE=1
```

MCP 保留 `InaccessiblePaths=/srv/example-demo` 及所有原有私有目录限制。确认 ExecStart 和模块路径不会继续指向旧发布目录。MCP 保留独立的修订开关、账号和凭据。Web 从旧发布目录迁出修订开关，在 `credentials_dir/revisions.env` 单独保存一行 `KG_MCP_REVISIONS=demo`（root 拥有，0600）。用必需的 `EnvironmentFile=/实际凭据目录/revisions.env` 替换 Web 单元原有的修订配置引用，保留其他现有配置。检查没有后续覆盖项。不要将其他配置或字节码写入发布目录。

切换前在隔离机用实际单元和合成凭据验证服务启动、修订审核、目录可见性和回退。首次维护前保存原单元及 drop-in、原配置、链接、备份和校验和。用独立恢复计时器保护首次迁移。失败时恢复这两项服务的原配置及链接，daemon-reload 后启动旧服务，复查修订审核和数据指纹。旧版本仍在回退期时禁止清理。后续 check/plan/apply 均检查两项服务的工作目录、隔离配置及修订文件，apply 预检失败时不停止服务。

发布脚本也属于受保护文件。变更后人工重建基线，用之后同策略的两个已签名版本演练，禁止跳过策略检查。真实演练完成前保持 timer 禁用。

## 首次准备

先在隔离机演练全流程。现场先确认网络和两库健康、无任何待验收、正式与 DEMO 版本及进程稳定。保存当前链接、单元、配置、运维文件、Web/MCP 代码及校验和。按旧手册执行 DEMO 备份和 verify，单独备份原 MCP 文件。确认可以完整撤回首次配置。没有恢复路径时停止。

1. 两端先准备仅本人可读写的临时目录（下例为 /var/tmp/kg-private），拒绝复用未知目录。在可信电脑检出经审核的完整 main 提交。核对 Actions 和合并记录。固定此 SHA，确认 Git 树干净。首次基线由管理员从该提交生成。将以下命令生成的包和该提交的 deploy/demo 下运维文件通过现有安全通道传输，逐项核对 SHA-256。

   ```sh
   test "$(git rev-parse HEAD)" = "$SHA" && python3 -I deploy/demo/bundle.py "$SHA" /var/tmp/kg-private/demo.tar
   ```

2. 确认现场 Web 和 MCP 运行文件与基线逐项相同。若有差异先查明、人工升级并验收。不要覆盖现场改动。安装 bundle.py、delivery.py、demo_check.py、demo_ops.py 和两份 example JSON 到现有 `$WEB_ROOT/ops`，目录、解释器、依赖和文件仅 root 可写。核对 demo_gate.py、共享检索固定目录和原服务配置，保留现场值。将实际共享配置保存为 /etc/kg-delivery/settings.json，使用已核实的独立集群 ID、数据库、域名或有效 IP 证书及 systemd 单元名。rollback_seconds 至少 900，建议 1200。
3. 用受信任的运维程序在服务器生成**新目录**，已有同名目录时停止检查。确保 releases 及父目录只有 root 可写，服务用户能遍历读取。示意命令在已设置 WEB_ROOT、ROOT、SHA 的 root 会话中执行。

   ```sh
   umask 022
   cd "$WEB_ROOT/ops"
   python3 -EBs - "$ROOT" "$SHA" <<'PY'
   from pathlib import Path
   import bundle, sys
   root, sha = Path(sys.argv[1]), sys.argv[2]
   bundle.install(Path('/var/tmp/kg-private/demo.tar').read_bytes(), sha, root / 'releases' / sha)
   PY
   ```

   仅在已备份且维护窗口内，将两项 DEMO 服务的 WorkingDirectory 统一为 `$ROOT/current/scripts`，使用各自非 root 账号、原有凭据及独立环境。确保加载该目录内的模块，禁用字节码写入。保留 Web 使用的受信任 ops 路径。先独立设置限时恢复旧链接和两项原单元的保护，再停两项 DEMO 服务，原子切换 current 到上述目录，重载单元后启动两项服务。首次切换与原现场布局有关，必须由管理员核对。不得改动正式进程、模型、索引或数据库。
4. 安装官方新版 /usr/bin/gh，核对 `gh attestation verify --help` 支持 --source-digest、--source-ref、--signer-workflow、--deny-self-hosted-runners。创建无登录、无附加组、无 sudo 和无数据库权限的系统用户及同名组 kg-fetch。仅 gh 命令降权运行。系统服务由 root 执行固定的本机运维程序，用于备份、读取进程、切换链接和控制 systemd。
5. 在 root 专用目录 /etc/kg-delivery（0700）以 0600 保存 github 和 mcp 两个文件。前者为仅此仓库的细粒度只读令牌（Contents、Actions、Attestations 读取及默认 Metadata），后者为已有的 DEMO MCP Bearer 值。用本机安全输入或安全存储传输，禁止粘贴到聊天、命令参数、仓库和日志。令牌轮换后同步更新。没有可用令牌则停止。不要使用正式令牌。
6. 将 delivery.service 和 delivery.timer 转存为 /etc/systemd/system/kg-delivery@.service 与 kg-delivery.timer。替换所有 example 路径、虚拟环境和两个 MCP 单元名（无 .service 后缀），校验 ReadWritePaths 和 ReadOnlyPaths。需要指定一个已授权、可唯一检索的案例时在 %i 后加 --case 和本机 ID。首次保持 timer 禁用。

## 从 #127 升级课程关系（#128）

按[课程关系升级手册](curriculum.md#管理员升级和验收)完成受保护文件核验、隔离演练、增量迁移与人工基线切换。签名包仅供运行，迁移从匹配合并提交的完整源码执行。真实待审稿保持不变。

## 从 #114 升级办园理念子类型（#115）

本体和数据库脚本受交付策略保护。暂停轮询，确认无 pending，核对两库隔离、可恢复备份、原注册表及图谱和共享指纹。按上文人工基线流程核验 main 合并提交与制品，另从同一提交取得 `db/philosophy_subtypes.sql`。只有新建库才需要初始化。

在隔离库演练后，暂停目标环境写入并启用独立限时回退。核对目标库身份和绑定，确认原有四个子类型与旧版本一致。仅在 DEMO 库用架构所有者执行 `psql -X -v ON_ERROR_STOP=1 -1 -f db/philosophy_subtypes.sql`（通过安全连接配置指定目标库）。此脚本可重复执行，只追加 `kg_label` 中办园理念的三个子类型，遇到定义冲突会中止。核对以下结果与同版 `ontology/ontology.json` 中的 `labels.Philosophy.subtypes` 一致。

```sql
SELECT subtypes FROM public.kg_label WHERE label = 'Philosophy';
```

同步更新 DEMO 的 Builder、本体、Web 和 MCP，检查七个选项、可用的 `get_ontology`、两库图谱、授权、向量和正式服务均符合预期。check 和 plan 通过后再 accept，保持轮询暂停。失败时在恢复写入前回退程序和基线，并从已核验的原值恢复该行子类型。若已有新类型的节点或稿件，保留数据，停止切换并人工核对。正式环境另行安排。

## 从 #112 升级岗位名称检查

按下方人工基线流程和[岗位名称检查升级](ai-access.md#从-112-升级岗位名称检查)执行。两份受保护 SQL 从同一合并提交单独取得，保持轮询暂停。确认原有自定义名称、匿名岗位、关系、向量和审批版本未变。写入测试只在隔离库执行，线上只读验收。

## 从 #110 升级人力资源共享

数据库脚本已变更，需人工更新可信基线。保持轮询暂停，核验无 pending、校验备份和 DEMO 绑定，在隔离库演练。按[岗位共享升级](ai-access.md#从-110-升级人力资源共享)执行同一合并提交中的 db/ai_search.sql 和 db/ai_sharing.sql，签名包不含这两份文件。保留当前模型配置、独立管理码和权限，未启用模型时跳过 kg_ai_note 授权。核对既有匿名岗位和可见集合不变，验证只读查询及正式服务隔离，check、plan 通过后再 accept。失败时配对回退程序及运维基线，保留审批数据。

## 从 #108 开放管理员设置

本次修改了受保护的 scripts/model_settings.py。暂停轮询，校验备份和两库隔离，人工更新 DEMO 签名基线。若 #108 仅升级了程序，按[系统设置手册](model-settings.md)在 DEMO 安装独立设置表，核对 Web 最小权限并为该环境安全生成、保管独立主密钥。已安装的环境复用原密钥。设置 KG_MODEL_SETTINGS_SCOPE=demo，尚未批准服务地址时留空 KG_MODEL_ALLOWED_URLS，保持审核关闭，不新增审核记录函数权限，不录入模型密钥。

只读验证 DEMO 顶栏不显示设置，AI 共享中验证独立管理码后可查看设置，关闭后重新锁定。未获批时验证无法调用模型。核对正式环境、授权、图谱和共享模型未变。check 和 plan 通过再 accept。失败时先关闭网页配置开关，再配对回退程序及基线，保留设置表和独立密钥。

## 从 #106 升级系统设置

新增包文件、Web 依赖和数据库表。暂停轮询，核对无 pending，验证备份与原基线。按[系统设置手册](model-settings.md)在 DEMO 单独安装。使用同一合并提交的 Web 依赖、数据库脚本、demo_gate.py、bundle.py、demo_ops.py 和签名包。新包增加受保护的 scripts/model_settings.py，禁止混用新旧验包程序。升级前保存原运维文件和虚拟环境，失败时配对回退。自动包不含数据库迁移和运维脚本。

管理员确认可接收待审资料的地址后才设置允许清单。保持模型关闭，不配置真实 API Key，不向外部发送测试或教学内容。使用隔离库与合成服务演练。核验正式服务、两库授权和向量未变，使用新基线执行 check 和 plan，全部通过后再 accept。继续暂停轮询，直到完成同策略双版本演练。

## 从 #104 升级隐私复核

暂停轮询并确认无 pending。核实两库隔离、授权与可恢复备份，按下文 #101 同一流程人工更新 DEMO 基线。根据[共享检查迁移](ai-access.md#从-101-升级共享检查)替换 Web 角色并核对新增权限。默认不配置模型，不向外发送资料。只读验收「待人工复核」、DEMO 无管理码拒绝、历史可见节点与关系、授权版本和向量不变。不要在真实库发起模型请求、授权或修改。用隔离库合成资料验证泛称可逐条审批、混合联系方式拦截、拒绝批量、改稿失效和超时转人工。失败时暂停共享和模型，保留新表与过滤策略，按配对基线回退程序。正式库单独安排。

## 从 #101 升级共享检查

本次涉及受保护的数据库和管理员脚本，需要按前文人工更新可信基线。暂停轮询，完成备份校验和隔离演练，按[共享检查升级步骤](ai-access.md#从-101-升级共享检查)在 DEMO 单独迁移。迁移 SQL 和 `scripts/ai_access.py` 从同一合并提交另取并核验，自动包不含这些文件。核对原有可见节点和关系集合完全一致，保留所有审批决定。线上仅作只读验收，岗位授权和修改复查用隔离库演练。更新 Web、Builder 和 MCP，执行 check、plan，核对正式环境和原有向量不变。全部通过后再 accept。恢复轮询前按前文完成同策略签名版本演练。

## 从 #97 升级独立关系授权

本次 `db/` 和 `deploy/` 有变化，旧基线会拒绝新版包。合并后先核对 main 的测试与签名产物，暂停定时器并确认无 pending。校验可恢复备份、独立库、两库指纹、原有授权和正式 PID。只在隔离环境演练两位老师补录、授权、撤回、过期冲突及回退。

按[关系授权迁移](ai-access.md#从已有共享管理升级关系授权)只升级 DEMO。SQL 需从同一合并提交独立取得并核验，自动包不含迁移。按上面的人工流程更新 DEMO Web、MCP、运维探针及可信基线。新版 `demo_check.py` 同时比对可见关系和后台关系授权版本。保持原有令牌、管理码、正式进程和唯一模型不变。

用获准的现有资料验证命中、关系可见范围、「复制补录资源指令」及「① 资料」「② 关系」。线上不投稿、不授权。核对 check、plan、图谱、向量和权限后才 accept。失败时按旧基线配对回退程序及探针，保留新权限表与过滤视图，暂停共享管理。按前文完成同策略两个签名版本演练后再恢复轮询。正式库另行安排。

## 从九工具版本升级

本次更新包含新的验收程序和运维报告脚本，交付策略摘要会变化。旧轮询无法自动切换到新版本。请先暂停定时器，等当前交付结束并确认无 pending，备份并校验数据、当前链接、旧运维目录和配置。按上面的人工基线流程核对合并提交、CI 和构建证明，保留独立回退保护，同步新版 DEMO 程序与同提交的 demo_check.py 等运维文件，勿手改策略摘要。旧版程序和探针必须配对回退。

无需数据库迁移或更换凭据。按已有授权核对实际工具集（read 7、drafts 8、write 11），只读验证 check_connection 的环境和权限、标准 POST、已认证 GET 返回 405、未认证返回 401。只在隔离库测试预检、续建和提交。check、plan 及正式进程、数据、授权指纹全部通过后才恢复原轮询设置。正式站另行人工发布，保持现有连接预算。

## 检查与演练

```sh
systemd-analyze verify kg-delivery@plan.service kg-delivery.timer
systemctl daemon-reload
systemctl start kg-delivery@check.service
systemctl start kg-delivery@plan.service
journalctl -u kg-delivery@check.service -u kg-delivery@plan.service -n 80 --no-pager
```

- 可在 check 单元命令追加 `--backup demo-实际备份名` 复核 backup_dir 下指定备份的两个文件摘要，另在隔离机做恢复测试。
- check 只读检查当前版本、文件、进程、图谱、共享计数、混合检索、按授权范围核对的工具清单和五项查询，检查 DEMO 令牌访问 /mcp-live 为 401。没有仅园内记录时记录跳过负样本。正式令牌正向查询始终标为未测。plan 额外下载、验签并暂存到临时目录，与基线比较。两者都不切换、不 accept、不写图谱。退出码 0 表示成功，非零时查最后一个完成的阶段和单元状态，禁止打印响应正文。首次须两次检查均通过并核对正式 PID、指纹及备份后，才可撤销首次恢复保护。
- 仅隔离机用两个不同且同策略的可信提交演练 apply。核对备份可恢复、切换成功、重复跳过。模拟 MCP 失败和进程中断，确认立即回退及计时器到期回退，Web 和 MCP 都回原版本、数据保留、正式 PID 未变。再验证错误摘要、旧版本、错误令牌、无授权或索引未就绪均阻断。禁止在真实腾讯云制造故障。
- 全部通过、管理员明确决定启用后运行 `systemctl enable --now kg-delivery.timer`，约每 10 分钟检查一次。先观察首个新提交。关闭用 `systemctl disable --now kg-delivery.timer`，检查正在执行的 apply 和 pending.json，勿中断正在进行的恢复。
- apply 与 demo_ops 共用锁。部署前备份并复核，切换前启动独立限时回退，前后比较正式 Web、MCP、检索、共享模型 PID、图谱指纹和共享授权，全部通过后 accept。服务执行上限 600 秒。失败已暂存的 SHA 不自动重试。备份目录保留 state.json 及校验和。检查旧版 check 结果和现场记录，人工处理后才重试。
- 主机重启会丢失临时回退计时器。如存在 pending.json 或回退失败，停用轮询，核对状态和备份后用同一配置执行 `demo_ops.py CONFIG rollback` 并检查两项 DEMO 服务，禁止直接删除 pending 或自动覆盖数据库。已经 accept 后如需降版，按人工维护流程回切已验证的旧链接并重新验收。

如已启用[独立客户端授权](agent-clients.md)，十一工具检查适用于可写授权。只读令牌需显式设置 --access read，含稿件读取权限时设置 --access drafts。

## 图谱变更历史与撤销（#118）

首次启用需人工升级基线和网关。按[图谱变更历史手册](graph-history.md)单独迁移目标库，先演练再切换。
