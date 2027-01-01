# 图谱变更历史与撤销

## 教师怎么用

云端启用后，等页面显示已同步，再打开「变更历史」。按账号、节点 ID（包括直接关联端点）、稿号或北京时间日期查询。节点和关系的数字描述原操作。「查看影响」列出撤销时会删除、恢复或还原的内容，展开一项可对照操作前后字段。

- 教师只能看本人保存或投稿的版本，可「申请撤销」。指定审核员或管理员在同一入口查看待审申请，核对后同意或驳回。正式账号不得自审撤销申请。
- 管理员可直接撤销未申请的版本，或执行已同意的申请。待审、已驳回、已撤销或有冲突时不能执行。DEMO 网页查看和操作均须独立管理码，关闭窗口后清空。勿将管理码交给 AI。
- 管理员在预览中点击「确认撤销」，再次确认才写入。预览五分钟后过期。版本或相关共享状态变化时请刷新。执行后会生成关联原记录的新版本，撤错可在新版本上再次撤销。
- 后续编辑过同一对象、恢复关系涉及改动过的端点、其他关系引用了待删节点、节点有文档分块、违反现行本体或超容量时，整批停止。即便后来改回相同值，也需人工核对。无关修改不受影响。恢复或改写的资料和相关关系需重新授权 AI，索引按原机制更新。
- MCP 的 drafts、write 权限可用 list_versions 分页查看本人版本号、时间、来源、数量和申请状态。write 还可调用 request_undo(version)，只提交申请。共用账号无法区分不同使用者。两个工具都不提供历史正文或执行能力。已通过的原稿仍保留，不能据此判断当前图谱内容。

## 部署与回退

本功能按环境显式启用。需先完成独立关系授权，核对 kg_ai_binding 只有目标环境一行。先备份并验证恢复，记录图谱、共享及向量指纹，暂停写入和自动交付。以架构所有者在目标库单事务运行同提交的 db/graph_history.sql，核对 kg_history_start.scope。脚本可重复执行，不会重置启用时间或补造旧记录。保留现有授权，按实际角色名增授以下权限。

```sql
GRANT SELECT ON public.kg_history_start TO web_role;
GRANT SELECT, INSERT ON public.kg_graph_version TO web_role;
GRANT SELECT, UPDATE(status, reviewer, decided) ON public.kg_undo_request TO web_role;
GRANT SELECT(node_id) ON public.kg_chunk TO web_role;
GRANT SELECT ON public.kg_version_summary TO mcp_role;
GRANT EXECUTE ON FUNCTION public.kg_request_undo(text,text,bigint) TO web_role, mcp_role;
```

MCP 角色不得读取历史表或修改图谱。Web 需要原有的图谱写权限、kg_ai_binding、kg_ai_status 和 kg_ai_edge_status 读权限。Web 和 MCP 均设置 KG_GRAPH_HISTORY 与本环境 KG_MCP_SCOPE 相同（demo 或 live）。MCP 还需开启原有稿件工具。沿用 KG_REVIEWERS 及 DEMO 独立管理码摘要。部署 graph_history.py、webapp.py、kg_mcp.py、knowledge.py、builder/index.html 和对应网关。分离部署时核对 /api/history 经过正确的登录分流。

本次新增包文件并修改受保护路径。按 [DEMO 手册](demo-delivery.md) 人工重建可信基线，配套升级 bundle、demo_ops、demo_gate、demo_check，数据库脚本从同一合并提交独立取得。启用后 DEMO 完整工具集按 read、drafts、write 分别为 7、9、13 项。先在隔离库验证首次启用、预览过期、并发冲突、撤销与再次撤销、跨库与权限、旧令牌不可读及故障回退。线上只读检查七类理念、变更列表、工具清单和业务指纹，确认无 pending 且 check 和 plan 通过后再 accept。正式发布另行批准。

失败时保持写入关闭，配对回退程序、环境开关、运维基线和网关。保留历史表及申请表。若旧版重新开放写入，历史会有缺口，需封存旧历史并核对建立新起点后才可重新开放撤销。离线编辑、直接 SQL 和运维导入均不进入云端历史，切勿在启用期间旁路写入。

## 保管

历史包含删除前的敏感正文。只在园内受限库保存，随备份加密，限制角色访问，禁止写入日志。启用前由园方确定保留期并定期检查空间。当前不自动清理。到期按保留政策停写并关闭历史，核对未处理申请、撤销链及备份后由库所有者整体轮换历史和起点，按政策销毁到期副本，不单独删除链中一条记录。需要跨批次任务撤销、跨版本比较或时间点恢复时另行规划。
