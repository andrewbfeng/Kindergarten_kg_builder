# 园所独立交付与恢复

管理员网页入口、独立备份服务及演练回执见[系统设置中的备份与迁移](backup-admin.md)。

适合单园管理员在自有 Linux 主机上安装新站，或同一园所在另一台主机恢复服务。先用合成数据完整演练。交付分为通用程序包、同园加密数据包、通过安全渠道单独保管的凭据与站点配置。跨园只交付程序包。每个环境使用独立数据库、系统用户、服务角色和密钥。

## 1. 交付前准备

- 推荐 64 位 Linux、Python 3.12、PostgreSQL 16（工具最低 15）、UTF-8、pgvector 与 pg_trgm。先准备空白独立数据库，优先由 DBA 预装扩展并禁止非所有者在 public 建对象。安装和恢复使用目标库架构所有者。业务进程切勿使用此身份。
- 工具在内存中加解密，明文序列化后上限 64 MiB，包括向量和历史。预留至少 1 GiB 额外内存并检查磁盘、模型权重、数据和备份空间。超限时停止，改用受控 PostgreSQL 备份恢复，避免截断。备份前核对应用与数据库版本，使用同版本交付包恢复，再单独做版本升级。
- 接收方准备 DNS 或证书覆盖的 IP、HTTPS、反向代理、访问控制、独立服务目录、依赖下载渠道与模型文件。离线环境在同平台先准备 Python wheel 和模型缓存。程序包不含数据库引擎、依赖轮子、模型权重、私有配置或 TLS 私钥。
- 交接时列明管理员、教师编号与稿件归属、审核员、服务账号、外部存储权限、模型审批范围、主密钥保管人、备份时间及允许停机时间。勿将密钥、访问码、备份或教学资料发到聊天或提交到 Git。

在干净可信的已审核 Git 提交根目录执行。打包取 HEAD 的跟踪文件，忽略工作区修改。对外交付前先检查包清单，独立可信渠道传递提交号和 SHA-256。

```sh
umask 077
python3 -m venv /opt/kg-tools
. /opt/kg-tools/bin/activate
python -m pip install -r requirements-web.txt
python deploy/portable.py package --file /private/site.tar.gz
```

接收方比对外部摘要后解压到新目录，切勿覆盖运行中的站点。每次使用工具前核对程序包。只信任园方交付的文件，包内清单用于检测意外变更，不能替代独立验签。

```sh
sha256sum /private/site.tar.gz
mkdir /opt/kg-received
tar -xzf /private/site.tar.gz -C /opt/kg-received
cd /opt/kg-received
python3 -m venv /opt/kg-tools
. /opt/kg-tools/bin/activate
python -m pip install -r requirements-web.txt -r requirements-mcp.txt
python deploy/portable.py verify-release
```

## 2. 新园安装或同园恢复

通过受限的 PostgreSQL service 和 passfile 预设连接，示例只传服务名称。先核对主机、端口、库名和身份。显式设置 KG_PORTABLE_DSN，避免误用默认连接。示例使用 live，DEMO 需单独设置 demo 和新的连接。两种初始化路径互斥，目标必须是空库。

**新园**执行下列命令，建空白图谱和当前本体，不导入任何业务资料。设置新的访问码和独立密钥。

```sh
export KG_PORTABLE_DSN='service=kg_empty_receiver'
python deploy/portable.py install --scope live
```

**同园迁移**先暂停自动发布、Web、MCP 投稿和索引写入，等待进行中的写入结束。备份使用一致的只读快照。备份密钥首次生成后单独加密保管，后续复用受控密钥。每次创建新文件，禁止复用路径。工具会校验加密数据包。将已验证副本异地保存，按园方留存要求轮换，定期恢复演练。

```sh
export KG_PORTABLE_DSN='service=kg_source'
python deploy/portable.py check --scope live
python deploy/portable.py keygen --key /private/transfer.key
python deploy/portable.py backup --scope live --key /private/transfer.key --file /private/site.kgb
python deploy/portable.py verify --scope live --key /private/transfer.key --file /private/site.kgb
```

在接收方单独交接密钥，文件归执行用户所有且权限 0600。先离线验证，再连接空库恢复。所有建表、导入及核验在同一事务内，失败后检查目标库状态。遇到中断或结果未知，先运行 check，禁止清空已有库。

```sh
export KG_PORTABLE_DSN='service=kg_empty_receiver'
python deploy/portable.py verify --scope live --key /private/transfer.key --file /private/site.kgb
python deploy/portable.py restore --scope live --key /private/transfer.key --file /private/site.kgb
python deploy/portable.py check --scope live
```

- 加密数据包只包含受支持的业务表数据和校验信息。恢复使用本地可信架构，校验字段、节点、关系、分块、稿件、共享状态、向量、模型设置密文及已安装的图谱历史和撤销申请。遇到不兼容的表、版本、环境或数据校验失败时中止。旧账号令牌和独立客户端授权一律不恢复，需重新签发。原始凭据及服务器账号不会随数据包迁移。
- 模型默认按 Qwen3-Embedding-0.6B、1024 维处理。源端与接收方需核实权重、查询指令、分词与归一化策略，使用 KG_PORTABLE_MODEL_ID 声明准确版本。工具比较声明摘要，不检查权重文件。若不能确认兼容，在目标端 verify 和 restore 显式追加 --rebuild-vectors。仅在新库清除三类向量，重建后才能启用语义检索。网站及 AI 索引可按[共享搜索](shared-search.md)重建，历史文档分块向量需另行补齐。维度变化需另行适配。
- 报告的 external_reference_fields 只统计含活动媒体引用的字段数。外部文件未打包，请另行移交存储和权限并抽查。model_key_required 为真时需单独恢复原模型配置主密钥。未完成解密验证和园方审批前保持模型配置与外部审核关闭，禁止沿用未确认的服务地址。

## 3. 启动与授权

请 DBA 在新环境创建两个全新、无额外权限和成员关系的专用登录角色，按实例限制连接，密码用安全渠道配置。禁止授予 PUBLIC 建表权限。确认新的连接配置指向接收方后再运行以下命令。此步骤只授予基础 Web、MCP 和已安装的历史功能所需权限，不能用于收窄已有角色权限。

```sh
python deploy/portable.py grant --scope live --web-role kg_new_web --mcp-role kg_new_mcp
unset KG_PORTABLE_DSN
```

- 以独立低权限系统用户使用包内 [Web 单元](../deploy/kg-web.service) 和 [MCP 单元](../deploy/kg-mcp.service) 作为模板，按实际目录调整 Python、工作目录和受限环境文件路径。Web 的 KG_DSN 只连接 Web 角色，MCP 的 KG_MCP_DSN 只连接 MCP 角色。用新的 KG_WEB_SECRET 使旧会话失效。按[教师账号说明](deploy-teachers.md)核对 KG_TEACHER_HASH、KG_ACCESS_HASHES 和 KG_REVIEWERS，恢复时保留原账号编号和稿件归属，停用账号不得复活。
- 两端的 KG_MCP_SCOPE、KG_MCP_DRAFTS、KG_MCP_REVISIONS、KG_AGENT_CLIENTS 与 Web 的 KG_AI_SHARING 都设置为目标环境。安装了图谱历史时在两端启用 KG_GRAPH_HISTORY。模型设置权限单独按[管理员配置](model-settings.md)核准。不要设置共享 KG_MCP_TOKEN。
- 在受限测试网络验证 Web 与 MCP。按 [MCP 手册](mcp.md)配置 HTTPS、Host、来源校验和服务端口。每个客户端重新申请独立令牌。语义服务与索引专用角色见[检索部署](ai-search.md)，按[Agent API](agent-api.md)核对可选 API。双环境特有的登录分流和进程隔离见 [DEMO 手册](deploy-demo.md)。不要将数据库、内部服务端口或备份目录开放给公网。
- 如需快速联调，可在包目录、两个独立的受限进程环境中分别运行以下命令。使用各自的虚拟环境和配置，确保仅绑定回环地址。

```sh
gunicorn --chdir scripts -b 127.0.0.1:18765 'webapp:create_app()'
python -m uvicorn kg_mcp:create_app --factory --app-dir scripts --host 127.0.0.1 --port 18769 --no-access-log
```

## 4. 验收与切换

1. 记录版本、captured 快照时间、elapsed_seconds、表行数、checks 摘要、外部文件和密钥交接状态。比较原站与新站的图谱、角色、未审稿、审核归属、节点和关系的 AI 可见集。核对原令牌在新站返回 401、无权限及跨库请求被拒绝、未共享记录不可查。
2. 在独立演练库使用合成数据验证登录、建图、投稿、审核、授权、撤销和恢复。核对现有代表性查询与索引覆盖率。正式切换前只读验收，不将测试资料写入业务库。
3. 从最终快照开始保持源端停写。新站验收通过后切换 HTTPS 入口，核对客户端可用，再开放唯一写入端。开放前失败可切回未变更的旧站。开放后若已产生新写入，先停写并保全两端数据，人工核对增量后再切换，禁止用老快照覆盖。撤销临时权限并按留存要求清理临时副本。记录停机时间、恢复点和未通过项。

本工具仅用于运维交付。系统设置中的备份界面和跨园选择性知识包另行推进，参见 #117。
