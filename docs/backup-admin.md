# 系统设置中的备份与迁移

## 管理员操作

正式库由 OWNER 打开「系统设置 → 备份与迁移」。DEMO 先在「AI 共享」中输入独立管理码，点击「管理员验证」，再选「备份与迁移」。普通教师、教研员、MCP 和离线版均无此权限。已有系统设置但未配置备份服务时，页面显示尚未启用。

1. 核对环境。点击「创建加密备份」并确认，任务在后台运行。关窗后任务仍会完成，重新打开或刷新检查结果。页面只跟踪此服务生成的备份，不会导入早期运维备份。
2. 「校验备份」重新计算最近一份密文、加密密钥和摘要文件的校验和，与创建时保存的记录比对。校验只能发现文件变化或不兼容。请另行验证私钥可用性、异地副本和实际恢复结果。校验失败时保全原文件并联系运维。
3. 展开「迁移影响预览」核对恢复点、节点、关系、稿件、历史版本数量和外部依赖。预览依据源备份，网页不会连接目标库。迁移需要同园、同环境、空白目标库。重签客户端令牌，独立交接人员权限、模型配置主密钥、模型、站点和媒体文件。执行前另做目标端预检。
4. 查看最近一次由运维回填的成功恢复记录。只有标注「对应当前备份」才能说明本份备份演练过。演练记录反映空库数据恢复，不代表异地整站已通过业务验收。

## 运维安装

本功能默认关闭。每个环境分开配置系统账号、Unix 套接字组、收件公钥、数据库和存储，避免给 Web、MCP 或共享检索进程增加数据库权限。备份服务单独使用[同一提交的 Portable 交付包](portable.md)，常规 DEMO 更新包只更新网页和 Web 程序。校验提交和包摘要，使用 Python 3.12 独立虚拟环境，在交付包根目录执行以下命令。

```sh
python -m pip install -r requirements-web.txt 'pyrage>=1.4,<2'
python deploy/portable.py verify-release
```

用园方独立保管的原生 age X25519 身份。核对公钥、私钥与离线副本可匹配后，只向服务提供 age 收件公钥。每份快照使用一次性 Fernet 密钥加密，密钥在内存中由公钥封装为 key.age。目录另含 data.kgb、无教学正文的 summary.json 和 sha256。此格式与旧版整站 age 备份分开保管。私钥不放在网站、源站备份进程或聊天里。

### 数据库权限

下例使用已启用图谱历史的 DEMO 数据库。由 DBA 先确认 kg_ai_binding 与 kg_history_start 仅绑定 demo，创建无成员关系、无建库建角色权限的独立登录角色 kg_backup_demo。仅授权连接目标库和下列对象，禁止通过 PUBLIC 或组角色继承其他权限，核对数据库访问控制。旧环境未建历史表时去掉最后三张表。正式库另建角色。

```sql
GRANT USAGE ON SCHEMA public TO kg_backup_demo;
GRANT SELECT ON public.kg_node, public.kg_edge, public.kg_chunk, public.kg_mcp_draft,
  public.kg_ai_withheld, public.kg_ai_access, public.kg_ai_edge_access, public.kg_ai_vector,
  public.kg_model_settings, public.kg_ai_binding, public.kg_label, public.kg_rel_type,
  public.kg_ai_current, public.kg_ai_link, public.kg_history_start, public.kg_graph_version,
  public.kg_undo_request TO kg_backup_demo;
ALTER ROLE kg_backup_demo SET default_transaction_read_only = on;
```

以只读账号核对 kg_mcp_token 和 kg_agent_client 无读取权限。服务启动检查环境绑定和高危授权，创建时从单库一致性只读事务取快照。备份明文序列化上限 64 MiB。提前测量峰值内存，按[首期手册](portable.md)预留空间，4 GiB 实例先在隔离机实测与模型同驻的余量。超限时改由运维使用受控数据库备份。

### 服务配置示例

使用固定系统账号 kg-backup-demo，主组 kg-backup-web-demo 仅供该服务和 DEMO Web 通信。准备只有备份进程可读的 PostgreSQL service 和 passfile，设置连接超时及语句超时。通过受保护的 /etc/kg/backup-demo.env 配置 KG_PORTABLE_DSN（例如 service=backup_demo）、PGSERVICEFILE、PGPASSFILE、KG_BACKUP_RECIPIENT，按实际模型核对 KG_PORTABLE_MODEL_ID。配置不可由 Web 或备份账号修改。以下示例按实际目录替换后用 systemd-analyze verify 检查。

```ini
[Unit]
Description=DEMO encrypted graph backups
After=network.target

[Service]
User=kg-backup-demo
Group=kg-backup-web-demo
WorkingDirectory=/opt/kg-backup-demo/release
EnvironmentFile=/etc/kg/backup-demo.env
ExecStart=/opt/kg-backup-demo/venv/bin/python deploy/backup_admin.py serve --scope demo --folder /var/lib/kg-backup-demo --socket /run/kg-backup-demo/admin.sock
StateDirectory=kg-backup-demo
StateDirectoryMode=0700
RuntimeDirectory=kg-backup-demo
RuntimeDirectoryMode=0710
UMask=0077
Restart=on-failure
RestartSec=10
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
LimitCORE=0

[Install]
WantedBy=multi-user.target
```

仅给对应 Web 单元添加以下 drop-in。KG_MCP_SCOPE 必须一致，DEMO 沿用 KG_AI_SHARING=demo 和独立管理码。模型配置功能可独立关闭。禁止将套接字映射为公网服务。先安装同提交的 demo_gate.py、Web 和 Builder，手动更新 DEMO 可信交付基线。无需修改图谱表结构或现有令牌。

```ini
[Service]
SupplementaryGroups=kg-backup-web-demo
Environment=KG_BACKUP_SCOPE=demo KG_BACKUP_SOCKET=/run/kg-backup-demo/admin.sock
```

新建间隔至少五分钟，同一时间只运行一个任务。一个目录达到 20 个备份子目录时停止新建，无自动删除。运维按保留政策归档、独立核验摘要并验证异地副本后再轮换旧目录。保留当前备份、status.json 和 drill.json。另存对应程序版本、受信摘要、模型版本和公钥标识。服务中断或磁盘满时先停止任务，核对空间和最后一次结果，保留未确认的目录，恢复后重新校验。

## 隔离演练及回填

1. 在受控隔离机准备同版本可信交付包、依赖和相同的 KG_PORTABLE_MODEL_ID。将整份编号目录安全复制至独立目录下，核对来自独立可信渠道的摘要，禁止仅凭同目录的 sha256 确认来源。选择全新空库并隔离外部访问。先用合成数据验证，再按授权使用业务备份。
2. 在隔离机运行以下命令。BACKUP_ID 为预览中的完整编号。私钥从受控的私有输入流读取，也可由钥匙串通过管道提供。不要把密钥写进命令参数、环境变量或日志。只在成功退出后传递回执。

```sh
umask 077
export KG_DRILL_DSN='service=empty_isolated_drill'
python deploy/backup_admin.py drill --scope demo --folder /private/received --id "$BACKUP_ID" \
  < /private/offline/identity.txt > /private/receipt.json
```

演练会解密并执行 Portable 空库恢复，核对数据、共享和令牌隔离，已有数据、版本、模型或环境不匹配时拒绝恢复。演练库包含敏感信息，按留存策略销毁或封存。回执仅含环境、编号、摘要、完成时间和耗时。运维人员需通过可信渠道核实回执来源，回执本身没有数字签名。

3. 在源站以备份服务账号核对编号、时间和摘要后回填。此命令只写本地演练记录，不写业务库。Web 接口不接受回执。按时间顺序录入。

```sh
python deploy/backup_admin.py record --scope demo --folder /var/lib/kg-backup-demo < /private/receipt.json
```

## 验收与回退

- 隔离环境按顺序验证拒绝非管理员、跨库连接、错误管理码及错误密钥，执行创建、校验、损坏检测、空库恢复、回填与重复恢复拦截。比对业务指纹，验证看到的回执属于预期备份。
- 线上默认只读核对设置、状态和权限。另经授权才创建业务备份、恢复演练或迁移。在线快照无法覆盖其后的新增数据。正式切换按[迁移手册](portable.md)停写、做最终快照并验收。
- 回退时先关闭网页任务入口，等待后台任务结束，移除 Web drop-in 和专用组授权，停止备份服务，按原部署流程回退 Web、网关和交付基线。保全已有备份、回执、密钥与对应版本程序，撤销不用的只读权限。不要向现役库执行恢复。
