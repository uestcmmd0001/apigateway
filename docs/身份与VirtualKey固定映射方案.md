# 身份与 Virtual Key 固定映射方案

## 1. 目标

实现员工 ID、业务系统 ID 与 LiteLLM virtual key 的固定绑定。

核心原则：

```text
员工 ID / 应用 ID 固定
Virtual Key 固定
真实供应商 API Key 可轮换
```

真实供应商 API Key 变化时，只修改网关服务端环境变量或密钥管理系统，不影响员工、业务系统、virtual key、模型权限、预算和审计归属。

## 2. 三层映射关系

```text
identity_id
  -> virtual_key
      -> model alias
          -> provider api key
```

示例：

```text
employee-001
  -> sk-litellm-virtual-key
      -> company-fast
          -> ZHONGZHUAN_API_KEY
```

当 `ZHONGZHUAN_API_KEY` 轮换后：

```text
employee-001
  -> sk-litellm-virtual-key
      -> company-fast
          -> ZHONGZHUAN_API_KEY_NEW
```

员工侧不需要改任何配置。

## 3. 输入台账

管理员维护：

```text
data/identity_mappings.csv
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `identity_type` | `user`、`app`、`team` |
| `identity_id` | 员工号、应用编号或团队编号 |
| `display_name` | 展示名称 |
| `team_id` | LiteLLM team id |
| `environment` | `dev`、`staging`、`prod` |
| `models` | 允许访问的模型，多个模型用 `;` 分隔 |
| `max_budget` | 预算 |
| `budget_duration` | 预算周期，如 `30d` |
| `rpm_limit` | 每分钟请求数限制 |
| `tpm_limit` | 每分钟 token 限制 |

示例：

```csv
identity_type,identity_id,display_name,team_id,environment,models,max_budget,budget_duration,rpm_limit,tpm_limit
user,employee-001,Alice,gateway-p0,dev,"company-fast;deepseek-chat",5,30d,60,60000
app,app-text-compare,Text Compare,gateway-p0,dev,"company-fast;company-embedding",20,30d,120,120000
```

## 4. 生成固定 Virtual Key

执行：

```bash
export LITELLM_MASTER_KEY="sk-..."
python3 scripts/sync_identity_keys.py
```

脚本会调用 LiteLLM 原生接口：

```text
POST /key/generate
```

并写入本地结果文件：

```text
data/issued_virtual_keys.csv
```

该文件包含真实 virtual key，已经被 `.gitignore` 忽略，不能提交到代码仓库。

## 5. 幂等策略

脚本默认是幂等的：

- 如果某个 `identity_type + identity_id + environment` 已经生成过 key，默认跳过。
- 如果需要重新生成 key，使用 `--rotate`。

示例：

```bash
python3 scripts/sync_identity_keys.py --rotate
```

注意：`--rotate` 会创建新 virtual key。旧 key 是否删除，需要管理员在 LiteLLM Admin UI 或 API 中处理。

## 6. 真实 API Key 轮换

真实供应商 API Key 在 `.env` 或密钥管理系统中维护：

```text
OPENAI_API_KEY
DEEPSEEK_API_KEY
ANTHROPIC_API_KEY
DASHSCOPE_API_KEY
ZHONGZHUAN_API_KEY
ZHONGZHUAN_API_BASE
```

轮换真实 key 时：

1. 更新 `.env` 或密钥管理系统中的供应商 key。
2. 重启 LiteLLM Proxy 或让部署系统刷新环境变量。
3. 验证模型调用。

不需要修改：

- `identity_id`
- virtual key
- key alias
- team id
- 模型权限
- 预算
- 限流
- Langfuse 审计归属

## 7. 审计归属

脚本在创建 key 时写入 metadata：

```json
{
  "identity_type": "user",
  "identity_id": "employee-001",
  "display_name": "Alice",
  "environment": "dev",
  "mapping_strategy": "fixed_identity_to_virtual_key"
}
```

这样后续可以按员工、应用、环境维度追踪调用。

## 8. P1 升级方向

P0 使用 CSV 维护映射关系。

P1 建议升级为：

```text
企业组织系统 / SSO
  -> 内部管理后台
      -> LiteLLM /key/generate
      -> LiteLLM /key/update
      -> key 审批、续期、禁用、回收
```

也就是说，P0 用脚本解决固定映射；P1 再做成正式管理后台。
