# 独立 DEMO 运维

适用于正式站点继续负责登录、演示站点独立升级的腾讯云 Ubuntu 主机。
操作工具位于 [deploy/demo](../deploy/demo/)。提交、合并和渲染模板都不会触发线上部署。

**先确认模型归属。** 本文首次接管流程用于 DEMO 独占模型。正式与 DEMO 共用模型时，先按[共享搜索手册](shared-search.md)合入配置并区分编码和检索单元。共享模式的常规升级只停启 DEMO Web 和 DEMO 检索，禁止停止 `search_unit`。

## 请求和数据边界

- 正式服务处理登录和退出。Nginx 仅转发 Cookie 给常驻身份分流服务的内部 `/_kg_route`。
  该服务校验 Flask 会话签名和 DEMO 账号标记，不读取数据库凭据。请求头不能选择上游。
  有效 DEMO 会话进入新版。无会话 Cookie 的请求和签名有效的其他账号交给原站点。
  两个站点仍各自校验账号权限。
- 签名无效、会话过期或 DEMO 账号标记不匹配时返回 403，拒绝读写。清除本站会话 Cookie
  后重新登录。若问题持续，检查登录服务、分流服务与 DEMO Web 的凭据。
- 升级或回退仅停启 DEMO Web 和搜索进程。分流服务保持运行，正式账号可继续使用原站点。
  若分流服务自身中断，两个站点的受保护请求都会失败，DEMO 请求不会回落到旧演示库。
  首次接管或维护分流服务时请安排维护窗口。
- 独立 PostgreSQL 实例只绑定回环地址。管理工具核对端口、库名、集群标识、数据库及节点表所有者，
  并拒绝含正式库的集群。Web 和搜索共用受限的 DEMO 角色。
  搜索只允许 `KG_SEARCH=demo`，索引和查询共用同一个进程与私有套接字。
- 禁止在此架构上运行旧的 `install-search.sh`、
  对正式库运行初始化、把正式环境文件传给 DEMO，或并行启动额外模型。

## 首次安装与现有环境接管

使用有 systemd 和 `LoadCredential` 的 Linux 主机、支持 `auth_request` 的 Nginx、
Python 3.11+、与服务端匹配的 PostgreSQL 客户端、已装 pgvector 和 pg_trgm 的独立 PostgreSQL。
准备 Web 虚拟环境（`requirements-web.txt`）、搜索虚拟环境和已下载的本地 safetensors 模型。
模型安装依赖见[教师端搜索说明](deploy-teachers.md#可选的教师端语义搜索18)，跳过旧版的安装和启用步骤。

1. 在仓库外创建 root 专用配置目录，复制 [example.json](../deploy/demo/example.json)
   为 `settings.json`。按实际机器填写全部字段。示例域名和集群标识不能用于部署。
   路径使用绝对路径，避免空格。程序文件不能使用符号链接。主机、端口、证书目录、服务名（不含扩展名）、
   目录、资源限制和等待时间均从配置读取。服务名称不能指向正式服务。
   旧配置需补齐独立的 `router_unit` 和 `router_port`，并按下文安装分流服务和更新 Nginx。
   仅替换程序目录无法完成这次接管。
2. 对照已知的独立实例控制台核对 `db_port`、`database`、`owner` 及
   `SELECT system_identifier::text FROM pg_control_system();` 的结果，将标识作为字符串填入
   `cluster_id`。核对 `live_database`、`live_db_port`、`live_unit` 与正式端实际值。
   若共用集群，先另建独立实例。不要从待验证的连接自动填充校验值。
3. 在 `credentials_dir` 通过受控的凭据管理渠道准备下表中的四个单行文件。
   目录权限 0700，文件权限 0600，所有者为 root。不要用命令行参数、日志或 Git 交付凭据。
   轮换时同步登录服务、分流服务和 DEMO Web，重启相关进程并复测真实登录。

| 文件 | 内容和读取方 |
| --- | --- |
| `owner` | 仅管理工具读取的独立库所有者凭据，需能执行 `pg_control_system()` |
| `database` | 演示应用角色的数据库凭据，交给 Web 与搜索进程 |
| `signer` | 与原登录服务一致的会话签名材料，分流服务、DEMO Web 和本机探测使用 |
| `stamp` | 原登录服务 DEMO 对应的完整 Werkzeug 哈希，分流服务、DEMO Web 和本机探测使用 |

4. 把 `deploy/demo/` 的已审查文件安装到 `root/ops/`。程序按版本放到
   `root/releases/<版本>/`，`root/current` 为指向当前版本的符号链接。
   版本名仅用字母、数字、下划线或短横线。程序、配置、运维工具和备份均不可由应用账号写入。
   当前版与候选版均需能加载网关和私有搜索服务。旧版未支持 `KG_SEARCH_SOCKET` 时，
   `runtime_dir` 需设为旧版使用的 `kg-search`。切勿让两个单元共用同一运行目录启动模型。
5. 已有环境先备份程序、数据库、现有服务定义和 Nginx 配置，再安装新的模板。
   从旧本体升级到 0.3.0 时按[课程关系迁移清单](curriculum.md)单独迁移，禁止在已有站点用 `init` 升级。
   旧版程序目录如缺少 `db/schema.sql`，从对应提交补齐。保留原程序和原数据卷。
   清点并移走会覆盖新配置的旧 DEMO drop-in。不要清除正式站点的文件或配置。
   首次切流、模板替换和跨架构迁移需要人工回退预案。下文的自动回退只覆盖接管后的版本切换。

以下命令在受控的管理员终端执行。先按配置设置非敏感路径变量
`ROOT`、`WEB_VENV`、`CONFIG`、`STAGE`，以及 `ROUTER_UNIT`、`WEB_UNIT` 和 `SEARCH_UNIT`。
`STAGE` 使用仓库外的私有空目录。

```bash
umask 077
ops() { "$WEB_VENV/bin/python" "$ROOT/ops/demo_ops.py" "$CONFIG" "$@"; }
ops render "$STAGE"
systemd-analyze verify "$STAGE/$ROUTER_UNIT.service" "$STAGE/$WEB_UNIT.service" "$STAGE/$SEARCH_UNIT.service"
```

仅新建空库时执行 `ops init "$VERSION"`。已有表会被拒绝。
由管理人员在独立库为应用角色授予 CONNECT、public 的 USAGE、本体表的 SELECT，
以及节点和关系的 SELECT、INSERT、UPDATE、DELETE。禁止授予建库、建表及正式库权限。
如需沿用旧演示数据，可向新的空实例恢复已核验的演示备份，复核角色、向量和关系后接管。
已有 DEMO 直接使用原独立库，无需导入或重置。

审查生成内容后安装三个单元，执行 `systemctl daemon-reload`。
先启动分流服务，确认监听独立的回环端口。停止原演示 Web 和搜索进程并确认退出，
再启动新的演示 Web 和搜索服务。确认三个单元均已设为开机启动。通过 `ops health` 后，
用生成的 `demo.conf` 替换原站点配置，避免重复定义限流区或 server。
执行 `nginx -t`，通过后再 reload。首次切流失败时恢复原 Nginx 和服务定义，
停止本次启动的三个单元，再按原顺序恢复。启动旧搜索前确认新进程已退出。

## 可选的 MCP 接入

按[云端配置](mcp.md#云端配置)单独迁移演示库、更新运维目录中的网关、设置 Web 和 MCP 的 `KG_MCP_SCOPE=demo`。仅升级版本目录不会替换网关。替换 Nginx 模板时保留 [MCP 双入口](mcp.md#双入口)和各自的服务配置。接管失败时先停用 MCP 入口。恢复备份时排除令牌表数据，防止已撤销的令牌复活。

### 可选的 AI 共享管理

已有按版本授权的 DEMO，按[共享管理](ai-access.md#启用与关闭)单独传输、核验并应用 `db/ai_sharing.sql`。只更新 DEMO Web 版本和运维目录的 `demo_gate.py`，确保同源 `/api/ai-sharing` 由原会话分流。仅 DEMO Web 设置 `KG_AI_SHARING=demo`。先不配摘要验证只读，再按需启用独立管理码。保留 MCP、索引、唯一编码器与正式服务原状。共享搜索环境按[共享部署](shared-search.md)核对版本切换流程。

验收应核对现有可见范围、向量状态和图谱指纹不变，共用登录无法自行授权。在隔离库测试完整写入流程。线上未经逐项确认不要为验收授权、撤回或改写资料。失败时同时回退 DEMO Web、网关及新增配置，按共享管理手册撤销新增权限。

## 常规升级与验收

在干净检出中核对待发的完整 Git 提交。仅打包运行文件，经受控渠道传输并在两端核对 SHA-256。
在服务器解包至新建版本目录，禁止覆盖现有版本。确认 Web 依赖与模型兼容。

```bash
git archive --format=tar "$VERSION" builder/index.html web/login.html db/schema.sql db/curriculum.sql \
  ontology/ontology.json scripts/kg.py scripts/webapp.py scripts/reviews.py scripts/service_guard.py scripts/search_service.py > "$STAGE/release.tar"
sha256sum "$STAGE/release.tar"
```

升级前确认向量已补齐、无人编辑且磁盘空间充足。记录正式服务进程、版本和搜索开关。
`ops deploy "$VERSION"` 拒绝并发待验收版本和 SQL 架构变更。工具用同一临时签名会话
核对原登录服务首页和独立分流服务的 DEMO 身份，校验备份，确认只有搜索主进程映射了权重。
这些检查失败时不会停服。工具记录节点、关系、分块及向量指纹，启动 systemd 回退定时器，
停止演示 Web 和检索，记录初始化阶段，仅对独立库执行候选版 `kg.py init`。
独占模式会确认模型已卸载再切换和重启。共享模式要求编码服务始终保持运行，只切换演示程序并恢复演示检索和 Web。
指纹变化或探测失败会触发回退。期间不要修改配置、发布目录、凭据或运维工具。

1. 执行 `ops health`。匿名直连 DEMO Web 根路径应返回 403，内部身份探测应返回 204。
   临时签名的 DEMO 会话需能读取新版页面和图谱，语义接口应可用。查看本机延迟、PID、
   内存和重启次数。工具复核登录端和分流服务，逐一检查服务单元，并按设备号和 inode
   核对搜索主进程映射的权重。支持模型目录下的 `*.safetensors` 文件及指向缓存的符号链接。
   该检查需要读取主机进程的 `/proc/*/maps`，无法检测复制到其他文件的权重。
2. 通过真实 HTTPS 网址分别重新登录 DEMO、管理员和教师。核对页面版本和搜索开关，
   验证案例脑图、分次活动、社区资源的保存与重登，核对语义搜索命中和公网耗时。
   仅在 DEMO 使用临时记录，验完只删除自己创建的记录。复核正式服务和数据未变。
3. 在 `rollback_seconds` 内通过全部检查后执行 `ops accept`。最终健康检查通过才撤销定时器。
   发现问题执行 `ops rollback`。会话断开后，超时任务仍会尝试回退。
   用 `systemctl list-timers` 核实定时器。瞬态定时器不跨主机重启，重启后如仍有
   `pending.json`，先执行回退并核实服务。

若候选版尚未开始初始化且链接仍指向旧版，回退会先恢复原 Web，跳过注册表初始化。
若已开始初始化，回退用旧版同步注册表并切回旧程序。独占模式发现其他模型进程时不会启动第二份搜索，
旧版链接有效时会尝试恢复 Web。回退失败会保留待验收标记。
回退保留验收期间产生的数据，不自动覆盖数据库。
新版独有的注册项不会被删除。涉及删除、数据变换或不兼容写入时，需另行设计迁移。
若回退本身失败，检查服务状态、独立库、凭据和旧版目录，排障后重试 `ops rollback`。
不要手工删除待验收标记。

## 备份与恢复

`ops backup` 可独立运行或由管理员定期调度。输出目录包含 `database.dump`、当前版本运行文件的
`program.tar` 和 `SHA256SUMS`。数据库使用自定义格式，生成时通过 `pg_restore` 完整解析，
程序逐文件比对。用 `ops verify "$BACKUP"` 复核两份校验和。没有清单的目录视为未完成。
备份含业务数据，保留在受限目录，按组织策略加密异地保存和清理，勿清理仍待验收的目录。
配置、服务定义、凭据和模型由各自的受控渠道单独保管。

恢复演练只使用另建的空白测试实例。先核对目标集群及备份校验和，再用
`pg_restore --exit-on-error --no-owner --no-acl` 导入，复核角色授权、节点、边及向量，
在隔离站点验证读取和保存。禁止将恢复命令直接指向正式库或仍在服务的演示库。

## 可选的自动交付

已启用共享检索和 MCP 的 DEMO 见[首次安装、验签和回退演练](demo-delivery.md)。
