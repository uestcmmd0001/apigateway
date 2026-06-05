# 创建 LiteLLM Virtual Keys

启动服务后，可以用 LiteLLM master key 创建 P0 测试 key。

## 1. 创建员工测试 key

```bash
curl -sS http://localhost:4000/key/generate \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "key_alias": "user-zhangsan-dev",
    "user_id": "zhangsan",
    "team_id": "gateway-p0",
    "models": ["company-fast", "deepseek-chat"],
    "max_budget": 5,
    "budget_duration": "30d",
    "rpm_limit": 60,
    "tpm_limit": 60000,
    "metadata": {
      "owner_type": "user",
      "owner_name": "zhangsan",
      "environment": "dev"
    }
  }' | jq .
```

## 2. 创建业务系统测试 key

```bash
curl -sS http://localhost:4000/key/generate \
  -H "Authorization: Bearer ${LITELLM_MASTER_KEY}" \
  -H "Content-Type: application/json" \
  -d '{
    "key_alias": "app-text-compare-dev",
    "user_id": "app-text-compare",
    "team_id": "gateway-p0",
    "models": ["company-fast", "company-smart", "company-embedding"],
    "max_budget": 20,
    "budget_duration": "30d",
    "rpm_limit": 120,
    "tpm_limit": 120000,
    "metadata": {
      "owner_type": "app",
      "owner_name": "text-compare",
      "environment": "dev"
    }
  }' | jq .
```

## 3. 使用 virtual key 测试

```bash
API_KEY="sk-..." MODEL="company-fast" ./scripts/test_openai_compatible.sh
```

然后进入 Langfuse 查看 trace：

```text
http://localhost:3000
```

