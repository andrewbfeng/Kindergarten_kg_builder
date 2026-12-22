# 系统设置 · AI 模型与隐私审核

## 管理员操作

使用受信任的 HTTPS 教师网站。勿在共享设备上保存密钥或管理码。

- 正式环境只有管理员在顶栏看到「系统设置」。普通教师及教研员没有管理权限。
- DEMO 顶栏不显示设置。打开「AI 共享」，在底部输入独立管理码，点击随输入出现的「管理员验证」。验证通过后打开「系统设置」。关闭窗口后需重新验证。
- 未批准任何模型服务时，管理员可以查看两个设置页。页面提示「暂无获准的模型服务地址」，不能保存新模型、测试连接或启用 AI 审核。人工复核照常可用。

1. 进入「系统设置 → AI 模型配置」。新增模型，填写服务商或平台、模型 ID 和 API Key。从园方已批准的 HTTPS 地址中选择对应的 OpenAI 兼容接口。同一服务可以保存多个模型，最多 32 个。服务商和模型名会显示在页面中，不要在名称或地址里填写密钥。
2. 「测试连接」仅向所选服务发送合成样例，可能计费。测试通过表示接口可达且能返回约定的风险分类，实际识别效果仍要按场景验证。不会读取图谱或保存设置。
3. 「保存模型」后，模型可在「AI 审核设置」中选择。密钥不回显，同地址留空可沿用，更换地址必须输入新密钥。编辑使用中的模型会关闭审核。删除当前模型也会关闭审核，旧备份可能仍有密文，停用时同时到服务商撤销密钥。
4. 选择审核模型、策略，勾选「启用 AI 辅助审核」并保存。标准策略检查身份和上下文，第二种策略额外提醒模型关注时间、地点、班级与家庭经历组合。启用前核实接收方、数据范围与留存规则已获批准。取消勾选再保存即可关闭。变更立即对后续请求生效，已经发出的请求无法撤回。
5. 在「AI 共享」中[逐条预览和确认](ai-access.md#逐条复核与可选模型)。模型不会自动扫描全库或授权。版本变化时关闭并重新打开复核界面。没有模型或服务异常时继续人工复核。共享搜索使用的向量模型不受这些设置影响。

## 首次安装或从 #106、#108 升级

每个环境单独处理。先完成该库的[独立关系和隐私复核升级](ai-access.md)。暂停自动交付，核验目标库绑定、版本、图谱和授权，验证备份可恢复，准备配对的旧程序、运维脚本和 Web 依赖。禁止在已有库运行 init。先在隔离库演练。

以下示例用于 DEMO。将 kg_web 改为该库独立的 Web 角色。正式升级另行批准，绑定检查改为 live。使用目标库的所有者在仓库根目录执行。不得授权 MCP、索引或共享模型账号读取模型配置。

```sql
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout = '5s';
LOCK TABLE public.kg_ai_scope IN SHARE MODE;
DO $$ BEGIN
    IF (SELECT array_agg(scope) FROM public.kg_ai_binding) IS DISTINCT FROM ARRAY['demo']::text[]
       OR to_regclass('public.kg_ai_edge_access') IS NULL
    THEN RAISE EXCEPTION 'Wrong binding or missing migration'; END IF;
END $$;
\i db/model_settings.sql
DO $$ BEGIN
    IF (SELECT count(*) FROM public.kg_model_settings JOIN public.kg_ai_binding USING(scope)) <> 1
    THEN RAISE EXCEPTION 'Invalid model settings scope'; END IF;
END $$;
GRANT SELECT, UPDATE(revision,sealed) ON public.kg_model_settings TO kg_web;
GRANT SELECT ON public.kg_ai_preview TO kg_web;
-- 仅在批准启用模型审核时由库所有者另行执行
-- GRANT EXECUTE ON FUNCTION public.kg_ai_note(text,text,text,text) TO kg_web;
COMMIT;
```

安装同提交 requirements-web.txt 到目标 Web 独立虚拟环境，核对 cryptography 可导入。更新 Web、Builder 和 scripts/model_settings.py。DEMO 还要更新独立部署目录的 demo_gate.py、demo_ops.py、bundle.py 和配套基线，见[交付手册](demo-delivery.md)。保护代码和配置文件，禁止记录请求体、响应体或认证头。

仅在目标 Web 的独立、受限环境文件中设置以下变量。已有的 KG_AI_SHARING、KG_MCP_SCOPE 必须与目标范围一致。密钥、数据库凭据和环境文件不能进入代码包、聊天或日志。

```ini
KG_MODEL_SETTINGS_SCOPE=demo
KG_MODEL_ALLOWED_URLS=
```

- 暂不接入模型时保持 KG_MODEL_ALLOWED_URLS 为空。获批后才填入服务地址，逗号分隔，路径精确匹配，例如 `https://approved.example.org/v1,https://school.example.org/v1`。同时确认上方 kg_ai_note 的授权。系统追加 /chat/completions，验证 HTTPS 证书，不跟随跳转。只配置可信服务和受控域名。在网络层限制出站目标。
- 每个环境使用独立的 Fernet 主密钥。下例在私有工作目录内创建全新的文件，安全安装为 Web 专用的第二个 EnvironmentFile。保留原文件用于后续升级。密钥应单独加密备份，禁止直接替换已使用的主密钥，否则无法解密。主密钥与模型服务的 API Key 相互独立。

```bash
umask 077
python3 - <<'PY'
from cryptography.fernet import Fernet
with open("model-key.env", "xb") as out:
    out.write(b"KG_MODEL_CONFIG_KEY=" + Fernet.generate_key() + b"\n")
PY
```

- 初次安装或修改服务端范围、主密钥、允许地址时重启目标 Web。此后管理已批准服务的模型、API Key 和审核策略无需重启。移除地址前先在页面关闭对应审核。
- 未设置 KG_MODEL_SETTINGS_SCOPE 时沿用 #106 的环境变量模式。切换到网页管理前移除旧 KG_AI_REVIEW_*，不会自动迁移旧密钥。新配置默认关闭审核，网络操作超时 10 秒。主密钥或模型配置不可用时不会回退到旧模型。
- 线上只读核验目标账号入口、普通用户无权限、DEMO 无管理码或错误管理码返回 403、验证前与关闭后不显示系统设置、初始模型列表为空且审核关闭。对比图谱、既有授权、向量和另一环境未变化。不录入真实密钥，不发起真实审核。用隔离库和本地合成服务验证保存、换钥、过期版本、测试、授权与删除。
- 失败时回滚未提交的事务。提交后如需回退，暂停自动交付，关闭网页管理和旧模型开关，停止目标服务并配对回退代码、依赖、网关及运维基线。保留密文、主密钥和共享审批记录，复核 Web 权限及可见集合后再恢复服务。恢复旧备份时先验证密钥和外发策略，防止重新使用已撤销的配置。
