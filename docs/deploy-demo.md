# 独立 DEMO 运维

适用于正式站点继续负责登录、演示站点独立升级的腾讯云 Ubuntu 主机。
操作工具位于 [deploy/demo](../deploy/demo/)。提交、合并和渲染模板都不会触发线上部署。

## 请求和数据边界

- 正式服务处理登录和退出。Nginx 仅转发 Cookie 给内部 `/_kg_route`，
  由 DEMO 网关复用 Flask 会话签名和当前 DEMO 账号哈希校验。请求头不能选择上游。
  只有有效 DEMO 会话进入新版。匿名和正式会话交给原站点处理。
- 网关拒绝过期的 DEMO 账号标记。校验服务中断时，受保护页面和 API 会返回错误，
  不向旧演示库转发写入。正式账号的页面也依赖这次校验，应安排维护窗口。
  若两端签名配置不一致，会话可能被当成匿名。切流前务必用真实登录检查分流。
- 独立 PostgreSQL 实例只绑定回环地址。管理工具核对端口、库名、集群标识、数据库及节点表所有者，
  并拒绝含正式库的集群。Web 和搜索共用受限的 DEMO 角色。
  搜索只允许 `KG_SEARCH=demo`，索引和查询共用同一个进程与私有套接字。
- 工具只管理独立 DEMO 的现有两个单元。禁止在此架构上运行旧的 `install-search.sh`、
  对正式库运行初始化、把正式环境文件传给 DEMO，或并行启动额外模型。

## 首次安装与现有环境接管

使用有 systemd 和 `LoadCredential` 的 Linux 主机、支持 `auth_request` 的 Nginx、
Python 3.11+、与服务端匹配的 PostgreSQL 客户端、已装 pgvector 和 pg_trgm 的独立 PostgreSQL。
准备 Web 虚拟环境（`requirements-web.txt`）、搜索虚拟环境和已下载的本地 safetensors 模型。
模型安装依赖见[教师端搜索说明](deploy-teachers.md#可选的教师端语义搜索18)，跳过旧版的安装和启用步骤。

1. 在仓库外创建 root 专用配置目录，复制 [example.json](../deploy/demo/example.json)
   为 `settings.json`。按实际机器填写全部字段。示例域名和集群标识不能用于部署。
   路径使用绝对路径，避免空格和符号链接。主机、端口、证书目录、服务名（不含扩展名）、
   目录、资源限制和等待时间均从配置读取。服务名称需对应现有独立单元，不能指向正式服务。
2. 对照已知的独立实例控制台核对 `db_port`、`database`、`owner` 及
   `SELECT system_identifier::text FROM pg_control_system();` 的结果，将标识作为字符串填入
   `cluster_id`。核对 `live_database`、`live_db_port`、`live_unit` 与正式端实际值。
   若共用集群，先另建独立实例。不要从待验证的连接自动填充校验值。
3. 在 `credentials_dir` 通过受控的凭据管理渠道准备下表中的四个单行文件。
   目录权限 0700，文件权限 0600，所有者为 root。不要用命令行参数、日志或 Git 交付凭据。
   轮换登录凭据时同步两端并复测真实登录。

| 文件 | 内容和读取方 |
| --- | --- |
| `owner` | 仅管理工具读取的独立库所有者凭据，需能执行 `pg_control_system()` |
| `database` | 演示应用角色的数据库凭据，交给 Web 与搜索进程 |
| `signer` | 与原登录服务一致的会话签名材料，仅 Web 和本机探测使用 |
| `stamp` | 原登录服务 DEMO 对应的完整 Werkzeug 哈希，仅 Web 和本机探测使用 |

4. 把 `deploy/demo/` 的已审查文件安装到 `root/ops/`。程序按版本放到
   `root/releases/<版本>/`，`root/current` 为指向当前版本的符号链接。
   版本名仅用字母、数字、下划线或短横线。程序、配置、运维工具和备份均不可由应用账号写入。
   当前版与候选版均需能加载网关和私有搜索服务。旧版未支持 `KG_SEARCH_SOCKET` 时，
   `runtime_dir` 需设为旧版使用的 `kg-search`。切勿让两个单元共用同一运行目录启动模型。
5. 已有环境先备份程序、数据库、现有服务定义和 Nginx 配置，再安装新的模板。
   旧版程序目录如缺少 `db/schema.sql`，从对应提交补齐。保留原程序和原数据卷。
   清点并移走会覆盖新配置的旧 DEMO drop-in。不要清除正式站点的文件或配置。
   首次切流、模板替换和跨架构迁移需要人工回退预案。下文的自动回退只覆盖接管后的版本切换。

以下命令在受控的管理员终端执行。先按配置设置非敏感路径变量
`ROOT`、`WEB_VENV`、`CONFIG`、`STAGE`，以及 `WEB_UNIT` 和 `SEARCH_UNIT`。
`STAGE` 使用仓库外的私有空目录。

```bash
umask 077
ops() { "$WEB_VENV/bin/python" "$ROOT/ops/demo_ops.py" "$CONFIG" "$@"; }
ops render "$STAGE"
systemd-analyze verify "$STAGE/$WEB_UNIT.service" "$STAGE/$SEARCH_UNIT.service"
```

仅新建空库时执行 `ops init "$VERSION"`。已有表会被拒绝。
由管理人员在独立库为应用角色授予 CONNECT、public 的 USAGE、本体表的 SELECT，
以及节点和关系的 SELECT、INSERT、UPDATE、DELETE。禁止授予建库、建表及正式库权限。
如需沿用旧演示数据，可向新的空实例恢复已核验的演示备份，复核角色、向量和关系后接管。
已有 DEMO 直接使用原独立库，无需导入或重置。

审查生成内容后安装两个单元，执行 `systemctl daemon-reload`。
先停止原演示搜索进程并确认退出，再启用这两个单元。通过 `ops health` 后，
用生成的 `demo.conf` 替换原站点配置，避免重复定义限流区或 server。
执行 `nginx -t`，通过后再 reload。首次切流失败时恢复原 Nginx 和服务定义，
停止本次启动的演示单元，再按原顺序恢复。启动旧搜索前确认新进程已退出。

## 常规升级与验收

在干净检出中核对待发的完整 Git 提交。仅打包运行文件，经受控渠道传输并在两端核对 SHA-256。
在服务器解包至新建版本目录，禁止覆盖现有版本。确认 Web 依赖与模型兼容。

```bash
git archive --format=tar "$VERSION" builder/index.html web/login.html db/schema.sql \
  ontology/ontology.json scripts/kg.py scripts/webapp.py scripts/search_service.py > "$STAGE/release.tar"
sha256sum "$STAGE/release.tar"
```

升级前确认向量已补齐、无人编辑且磁盘空间充足。记录正式服务进程、版本和搜索开关。
`ops deploy "$VERSION"` 拒绝并发待验收版本和 SQL 架构变更。它会校验备份，
记录节点、关系、分块及向量指纹，启动 systemd 回退定时器，停止原演示进程，
检查模型已卸载，仅对独立库执行候选版 `kg.py init`，切换链接并启动搜索和 Web。
指纹变化或探测失败会触发回退。期间不要修改配置、发布目录、凭据或运维工具。

1. 执行 `ops health`。匿名直连站点根路径应返回 403，内部身份探测应返回 204。
   临时签名的 DEMO 会话需能读取新版页面和图谱，语义接口应可用。查看本机延迟、PID、
   内存和重启次数。工具检查模型文件只被搜索主进程映射。
2. 通过真实 HTTPS 网址分别重新登录 DEMO、管理员和教师。核对页面版本和搜索开关，
   验证案例脑图、分次活动、社区资源的保存与重登，核对语义搜索命中和公网耗时。
   仅在 DEMO 使用临时记录，验完只删除自己创建的记录。复核正式服务和数据未变。
3. 在 `rollback_seconds` 内通过全部检查后执行 `ops accept`。最终健康检查通过才撤销定时器。
   发现问题执行 `ops rollback`。会话断开后，超时任务仍会尝试回退。
   用 `systemctl list-timers` 核实定时器。瞬态定时器不跨主机重启，重启后如仍有
   `pending.json`，先执行回退并核实服务。

回退切回旧程序并用旧版初始化同步注册表，保留验收期间产生的数据，不自动覆盖数据库。
新版独有的注册项不会被删除。涉及删除、数据变换或不兼容写入时，需另行设计迁移。
若回退本身失败，检查服务状态、独立库、凭据和旧版目录，排障后重试 `ops rollback`。
不要手工删除待验收标记。

## 备份与恢复

`ops backup` 可独立运行或由管理员定期调度。输出目录包含 `database.dump`、七个运行文件的
`program.tar` 和 `SHA256SUMS`。数据库使用自定义格式，生成时通过 `pg_restore` 完整解析，
程序逐文件比对。用 `ops verify "$BACKUP"` 复核两份校验和。没有清单的目录视为未完成。
备份含业务数据，保留在受限目录，按组织策略加密异地保存和清理，勿清理仍待验收的目录。
配置、服务定义、凭据和模型由各自的受控渠道单独保管。

恢复演练只使用另建的空白测试实例。先核对目标集群及备份校验和，再用
`pg_restore --exit-on-error --no-owner --no-acl` 导入，复核角色授权、节点、边及向量，
在隔离站点验证读取和保存。禁止将恢复命令直接指向正式库或仍在服务的演示库。
