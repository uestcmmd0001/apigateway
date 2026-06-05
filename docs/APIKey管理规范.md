# API Key 管理规范

## 1. key 类型

| 类型 | 示例 | 用途 |
| --- | --- | --- |
| 员工 key | `user-zhangsan-dev` | 员工开发测试 |
| 团队 key | `team-ai-platform-dev` | 团队共享测试环境 |
| 应用 key | `app-text-compare-prod` | 业务系统生产调用 |
| 管理 key | `LITELLM_MASTER_KEY` | 管理员创建模型和 key |

## 2. 命名规则

```text
user-{name}-{env}
team-{team-name}-{env}
app-{app-name}-{env}
```

环境：

```text
dev
staging
prod
```

## 3. 必填元数据

创建 key 时应填写：

```json
{
  "owner_type": "user | team | app",
  "owner_name": "调用主体名称",
  "environment": "dev | staging | prod",
  "purpose": "用途说明"
}
```

## 4. 权限建议

- 开发环境默认只开放低成本模型。
- 生产环境按系统需要开放模型。
- 高成本模型需要单独申请。
- embedding 和 chat 模型分开授权。
- 禁止业务系统使用 `*` 模型权限。

## 5. 预算和限流建议

P0 建议：

| 类型 | 月预算 | RPM | TPM |
| --- | --- | --- | --- |
| 员工 dev | 5 USD | 60 | 60000 |
| 团队 dev | 50 USD | 300 | 300000 |
| 应用 dev | 20 USD | 120 | 120000 |
| 应用 prod | 按业务评估 | 按业务评估 | 按业务评估 |

## 6. 回收规则

- 员工离职后禁用个人 key。
- 业务系统下线后禁用应用 key。
- 泄露风险发生后立即轮换 key。
- 长期无调用 key 定期清理。

