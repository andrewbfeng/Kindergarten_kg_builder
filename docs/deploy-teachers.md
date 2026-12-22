# 教师网站运维

**使用独立程序和独立数据库的 DEMO 请遵循[独立 DEMO 运维手册](deploy-demo.md)。**
下文的双库同步升级、旧版搜索安装和正式站点重启步骤只适用于原架构。

同一 HTTPS 网址支持三种访问码，登录后看顶部的身份标记。切换身份时先退出再登录。

- 管理员使用原访问码，进入正式图谱。清空全部内容需要输入「清空」确认。
- 教师各自使用独立访问码（T01 至 T05），共享正式图谱，可新增、编辑、逐条删除。访问码只区分登录身份，不记录逐笔编辑历史。
- 演示码进入单独的 kg_demo 数据库。演示用户共享这份示例，可编辑、导入、删除和清空。点击「载入示例」可以重新加载原始的 20 个节点和 24 条关系。

会话有效期为 12 小时。个人电脑上的旧版、GitHub Pages 和离线文件各自保留原数据。
云端初始图谱为空。不要录入幼儿姓名、照片、健康信息或其他个人信息。

## AI 模型管理

管理员启用[系统设置](model-settings.md)后可维护模型、测试连接及选择隐私审核策略。

## 个人 MCP 令牌

启用后，从「连接 AI 助手」或旧版「MCP 令牌」进入[个人令牌管理](mcp.md#申请与管理个人令牌)。网站账号停用、访问码泄漏或重新分配时，务必同时[撤销对应令牌](mcp.md#停用与恢复)。恢复备份时不要重新启用已撤销令牌。

## 录入与同步

点击「新建案例」，输入名称、目的等信息，保存后再关联资源。
在离开页面前确认顶部显示「已保存到云端」或「已同步到云端」。
可见且没有打开编辑框的页面每 12 秒检查更新。若两人基于同一旧版本保存，
第二次提交会被拒绝。先导出 JSON 留下本地副本，重新载入，再补录自己的改动。
断网时保持页面打开，网络恢复后点「重试保存」。单次请求限制为 4 MiB。
正式图谱隐藏了示例替换和 JSON 导入。需要迁移旧数据时应先备份，
再单独核对和导入文件。导出的文件需妥善保管。

## 生产环境

- 源仓库中的 Compose 服务负责 PostgreSQL，见 [数据库说明](deploy-tencent.md)。
  网站使用受限角色 kg_web，只能查询本体、读写节点和关系。数据库只监听本机。
- 运行目录为 /opt/kg-web/app，依赖在 /opt/kg-web/venv，服务为 kg-web.service。
  部署使用 builder/index.html、web/login.html、scripts/kg.py、scripts/webapp.py、scripts/model_settings.py、scripts/service_guard.py、scripts/reviews.py、scripts/search_service.py 和 ontology/ontology.json。
  更新这些文件后重启 kg-web。仅在源仓库执行 git pull 不会改变正在运行的网站。
- /etc/kg-web.env 仅限 root 读取，包含 KG_DSN、PGPASSWORD、KG_WEB_SECRET 和
  KG_TEACHER_HASH（原管理员码哈希）、KG_DEMO_DSN（演示库连接）及 KG_ACCESS_HASHES。
  KG_ACCESS_HASHES 为单行 JSON，键是 T01 等编号或 DEMO，值为 Werkzeug generate_password_hash
  对完整访问码生成的哈希。访问码格式为编号、短横线和随机字符串。变更或移除对应哈希并重启
  kg-web 后，仅相应身份的旧会话失效。若要使全部会话失效，更换 KG_WEB_SECRET 并重启。
  演示库使用同一版本的表结构和独立受限角色 kg_demo_web，初始化时只向该库导入 data/sample_graph.json。
  明文访问码应单独交付，禁止加入 Git。
- Nginx 终止 HTTPS，将请求转发到 127.0.0.1:18765。deploy/kg-web.nginx 中的
  KG_HOST 在安装时替换成公网 IP。80 端口用于证书验证和跳转，443 用于 HTTPS。
  kg-renew.timer 每天两次调用 /opt/kg-acme/bin/certbot，成功续期后重新加载 Nginx。
- 每天 03:30 在服务器 /var/backups/kg 备份正式图谱，保留 14 天。备份与数据库位于同一台机器。

常用检查命令

```sh
sudo systemctl is-active kg-web nginx kg-renew.timer cron
sudo journalctl -u kg-web -n 30 --no-pager
sudo systemctl list-timers kg-renew.timer
sudo /opt/kg-acme/bin/certbot certificates
cd ~/Kindergarten_kg_builder
sudo ./deploy/status.sh
```

## 验证

安装 requirements-dev.txt 后执行 ./scripts/test.sh。验证教师与演示图谱隔离时，分别设置
`KG_TEST_DSN` 和 `KG_TEST_DEMO_DSN`，指向两个独立的临时测试库。测试会清空两库的图谱数据。
GitHub Actions 自动创建这两个库并运行隔离测试。
浏览器联调需单独准备空测试库，配置 KG_DSN 后运行 python scripts/kg.py init。
为临时服务设置随机 KG_WEB_SECRET 和 test-password 的测试哈希 KG_TEACHER_HASH，
在 scripts 目录执行 gunicorn -b 127.0.0.1:18766 'webapp:create_app()'。
仅限本机或 SSH 隧道访问。运行 node tests/cloud-smoke.mjs 验证两位教师的操作。
请勿将测试服务接入生产数据库或公开到互联网。

## 升级活动与案例本体（#20、#22、#23、#25）

先备份正式库和演示库。用各库的架构所有者分别设置 `KG_DSN`，在新版仓库执行
`python scripts/kg.py init`，为两个库各更新一次注册表。保留已有节点、关系和向量。
无需重新导入示例。受限的网站账号不负责修改注册表。

在两个库中分别运行以下查询，确认有“活动”和“包含活动”，再同步上文的运行文件，包括
`ontology/ontology.json`、`scripts/kg.py` 和 `builder/index.html`。重启 kg-web 和已启用的 kg-search，刷新页面。

```sql
SELECT label, zh, subtypes, properties FROM kg_label WHERE label IN ('Activity', 'Case');
SELECT rel_type, from_labels, to_labels FROM kg_rel_type WHERE rel_type = 'HAS_ACTIVITY';
```

在演示库新建案例，确认子类型有幼儿成长主题活动、魔方空间探究活动、四季节气节庆活动、
兴趣培育社团活动四项，形式可独立选择“主题式活动”或“项目式学习”。
旧案例保留原分类，老师可在编辑时改选。原先的“主题活动”随案例保存统一为“主题式活动”。
填写案例缘起，在主题网络中添加分支和想法，保存后重新打开，核对脑图、案例总结与反思及成熟度。
新案例的成熟度可选草稿、试行、结项、获奖。旧记录中的“最佳实践”由老师手动改选，系统不会自动认定为获奖。
已移除的案例字段不再显示，原值仍保留在数据和 JSON 导出中。
在案例的“活动”分组添加活动，
检查次序、活动记录和表征在重新登录后仍然保留。媒体地址会随图谱共享和导出，
请使用权限受控的固定地址，勿粘贴签名链接、访问密钥或幼儿个人信息。

## 升级办园理念与资源（#28、#29）

先备份目标库和对应的程序。仅升级独立 DEMO 时，确认连接指向新版演示库，只在该库用架构所有者运行
`python scripts/kg.py init`，同步该实例的本体、Builder、`scripts/kg.py` 和 `scripts/webapp.py` 并重启该实例。
旧版服务不接受新版资源的布尔标记，不能让两个版本共用同一份图谱。

- 办园理念不再显示优先级和标签，编辑旧记录时保留原值。其他节点的标签不受影响。
- 资源按用途选择子类型。园外资源勾选“社区资源（园外）”，未勾选为园内。保存后重新登录，检查关联列表和资源详情。
- 旧版 `Community` 资源读取时自动勾选，子类型留空待补。更新注册表不会批量改写原有记录、检索文本或向量。修改资源后，新内容按正常流程重新索引。

## 可选的教师端语义搜索（#18）

默认关闭。启用后，搜索框立即列出关键词命中，停止输入 350 毫秒后再显示最多 5 条相近内容。
点击条目查看节点。相近结果按向量距离排序，可能与问题无关。没有对应案例时也会返回近邻。
查询限 256 个字符。每个网站进程只允许一个请求等待模型，繁忙或失败时仍能用关键词，保存流程无需等待模型。
离线文件继续仅在浏览器内匹配关键词。

### 先在 DEMO 启用

以下命令适用于已按上文运行的 Ubuntu 教师网站。从同一版本的仓库根目录执行。
先备份两库、网站目录和环境文件，确认两个 DSN 指向不同的库、对应角色可读写 kg_node。
模型需要独立的 CPU 环境。先用普通用户准备依赖和模型，然后交给 root 保管。
无需开放端口。不要同时运行命令行 embed 或 search，以免再加载一份模型。

```bash
sudo apt-get install -y python3-venv
sudo install -d -m 0755 -o "$(id -un)" /opt/kg-search
umask 022
python3 -m venv /opt/kg-search/venv
/opt/kg-search/venv/bin/pip install torch --index-url https://download.pytorch.org/whl/cpu
/opt/kg-search/venv/bin/pip install -r requirements-embed.txt
/opt/kg-search/venv/bin/modelscope download --model Qwen/Qwen3-Embedding-0.6B --local_dir /opt/kg-search/model
sudo chown -R root:root /opt/kg-search
sudo chmod -R a+rX /opt/kg-search
sudo ./deploy/install-search.sh
sudoedit /etc/kg-web.env
```

在环境文件中设置单独一行 `KG_SEARCH=demo`，保留其余配置。安装脚本只更新网站文件和服务定义。
kg-search 与 kg-web 使用同一动态用户 kg-web，仅经私有 Unix 套接字通信。
模型离线推理，每批最多两条，每条先截取前 4096 个字符，再限制在 512 个 token 内。
后台启动时处理一次，每轮结束后等待 30 秒。已有向量直接复用。

```bash
sudo systemd-analyze verify /etc/systemd/system/kg-search.service
sudo systemctl enable --now kg-search
sudo systemctl restart kg-web
sudo journalctl -u kg-search -n 30 --no-pager
sudo systemctl show kg-search -p MemoryCurrent -p MemoryPeak -p NRestarts
free -h
```

1. 重新登录 DEMO，确认示例已载入。等首轮完成，搜索「孩子睡不着」，检查相近列表中是否出现午睡案例。用浏览器网络面板查看 POST /api/search 的用时和 available 字段。正式账号此时只做关键词匹配。
2. 修改一条演示案例并保存，确认同步正常。用演示库执行 `SELECT count(embedding), count(*) FROM kg_node;` 检查下一轮是否补齐。多人同时搜索和保存时复查峰值、可用内存和重启次数。服务内存上限为 2304 MiB，接口等待模型最多 3 秒。
3. 在演示阶段执行 `sudo systemctl stop kg-search`，确认关键词和保存可用，再启动服务。若资源充足且结果合适，将环境文件改为 `KG_SEARCH=all`，执行 `sudo systemctl restart kg-search kg-web`，刷新页面。正式库会独立补齐向量。
4. 回退时删除 `KG_SEARCH` 一行，执行 `sudo systemctl restart kg-web` 和 `sudo systemctl disable --now kg-search`。刷新页面即可，不需要改动表结构或清空数据。
