# 大模型网关 P0 工程

本目录用于搭建 LiteLLM Proxy + Langfuse 的大模型网关 PoC。

当前目标：

- 用 LiteLLM Proxy 提供统一 OpenAI-compatible API。
- 用 LiteLLM virtual key 区分员工、团队、业务系统。
- 用 Langfuse 记录请求、响应、token、成本、延迟和错误。
- 当前 MVP 直接使用 LiteLLM UI 管理 virtual key，使用 Langfuse 做审计，使用 quota 页面查看用量。
- 先完成服务端最小闭环，不改 LiteLLM 和 Langfuse 源码。

## 目录结构

```text
apigateway/
  README.md
  docker-compose.yml
  .env.example
  config/
    litellm_config.yaml
    quota_config.yaml
    hooks/quota_guard.py
  scripts/
    test_openai_compatible.sh
    run_parallel_tasks.py
    query_quota_usage.py
    serve_quota_ui.py
    create_virtual_keys.md
  docs/
    源码对齐说明.md
    接入说明.md
    APIKey管理规范.md
    日志与隐私策略.md
  reference/
    litellm/
    langfuse/
```

`reference/` 只作为源码阅读参考，不作为运行时依赖。

## P1 模型分组与 token 统计

当前第一版 quota hook 默认只统计，不拦截请求。配置在 `config/quota_config.yaml`：

- `model_groups`：把 LiteLLM 模型别名映射到 `local`、`domestic`、`foreign` 等模型组。
- `groups.*.daily_token_limit`：每个模型组的默认每日 token 限额。
- `user_group_quotas`：给特定员工或调用方覆盖模型组限额。
- `enforcement_enabled`：设为 `true` 后，hook 会在请求前检查今日额度并对超限请求返回 429。

重启 LiteLLM 后，调用会写入 `data/quota_usage.sqlite`。常用查询命令：

```bash
python3 scripts/query_quota_usage.py models
python3 scripts/query_quota_usage.py groups
python3 scripts/query_quota_usage.py users
python3 scripts/query_quota_usage.py remaining employee-001
```

如果要打开强制限额，需要先确认统计准确，然后把 `docker-compose.yml` 中 LiteLLM 的 `QUOTA_ENFORCEMENT_ENABLED` 改成 `"true"`，或把 `config/quota_config.yaml` 里的 `enforcement_enabled` 改成 `true` 并移除环境变量覆盖。

本地 quota 服务也提供网页和 JSON API，供用户或管理界面查询：

```bash
python3 scripts/serve_quota_ui.py
```

网页：

```text
http://127.0.0.1:8090
```

JSON API：

```text
http://127.0.0.1:8090/api/summary?caller_id=employee-001
```

## 编程工具接入

后续不再维护自研 VSCode 插件。AI 编程入口优先使用 Claude Code、Codex 等原生工具：

- base URL 指向 LiteLLM 网关：`http://localhost:4000/v1`
- API key 使用 LiteLLM virtual key。
- 模型使用 LiteLLM 暴露的别名，例如 `company-fast`、`company-smart`、`qwen-plus`、`claude-sonnet`。

使用量、剩余额度和审计信息保留在 quota 页面、LiteLLM UI 和 Langfuse 中查看。

## 快速启动

1. 复制环境变量文件：

```bash
cp .env.example .env
```

2. 修改 `.env`，至少填写或确认：

```bash
ZHONGZHUAN_API_KEY=
ZHONGZHUAN_API_BASE=
ANTHROPIC_API_KEY=
ANTHROPIC_API_BASE=
DASHSCOPE_API_KEY=
LITELLM_MASTER_KEY=
LITELLM_SALT_KEY=
LANGFUSE_PUBLIC_KEY=
LANGFUSE_SECRET_KEY=
LANGFUSE_HOST=http://langfuse-web:3000
NEXTAUTH_URL=http://localhost:3000
LANGFUSE_INIT_PROJECT_PUBLIC_KEY=
LANGFUSE_INIT_PROJECT_SECRET_KEY=
LANGFUSE_INIT_USER_EMAIL=
LANGFUSE_INIT_USER_PASSWORD=
```

3. 启动服务：

```bash
docker compose up -d
```

4. 查看服务：

```text
LiteLLM Proxy: http://localhost:4000
LiteLLM Admin UI: http://localhost:4000/ui
Langfuse Web: http://localhost:3000
```

5. 启动 quota 页面/API：

```bash
python3 scripts/serve_quota_ui.py --host 0.0.0.0 --port 8090
```

本机访问：

```text
http://127.0.0.1:8090
```

服务器访问：

```text
http://服务器IP:8090
```

6. 在 LiteLLM UI 创建 virtual key：

```text
http://localhost:4000/ui -> Virtual Keys -> Create Key
```

7. 测试单次调用：

```bash
./scripts/test_openai_compatible.sh
```

也可以指定从控制面复制出来的 virtual key：

```bash
API_KEY="sk-..." MODEL="company-fast" ./scripts/test_openai_compatible.sh
```

8. 测试三个 AI 任务并行：

```bash
API_KEY="sk-..." python3 scripts/run_parallel_tasks.py
```

默认会并行执行：

| 任务 | 默认模型 |
| --- | --- |
| 文本摘要 | `company-fast` |
| 差异分析 | `qwen-plus` |
| 风险点提取 | `company-smart` |

执行后进入 Langfuse 查看 trace，并按 `employee_id`、`task_id`、`task_type` 等 metadata 检索。

## 固定员工 ID 与 Virtual Key

P0 已提供 CSV + 脚本方案，用于固定员工或业务系统与 LiteLLM virtual key 的映射。

1. 编辑身份映射表：

```text
data/identity_mappings.csv
```

2. 启动 LiteLLM 后生成 virtual key：

```bash
export LITELLM_MASTER_KEY="sk-..."
python3 scripts/sync_identity_keys.py
```

3. 生成结果会写入：

```text
data/issued_virtual_keys.csv
```

该文件包含真实 virtual key，已被 `.gitignore` 忽略，不要提交。

真实供应商 API Key 轮换时，只更新 `.env` 中的 `ZHONGZHUAN_API_KEY`、`DASHSCOPE_API_KEY` 等变量，不影响员工 ID、业务系统 ID 与 virtual key 的绑定关系。

详细说明见：

```text
docs/身份与VirtualKey固定映射方案.md
```

## P0 验证重点

- `company-fast` 能通过 LiteLLM 调用成功。
- 不同 virtual key 能区分调用来源。
- Langfuse 能看到调用 trace。
- 能看到 prompt、response、token、成本、延迟、错误。
- 能用 LiteLLM 限制 key 可访问模型、预算和限流。
- LiteLLM UI 能生成 virtual key、限制模型权限、查看 key 状态。
- `run_parallel_tasks.py` 能使用同一个 virtual key 并行完成 3 个 AI 任务。

## 测试服务器部署

当前服务器部署不启用 `control-plane`，因此不占用 `8080`，也不需要构建 `python:3.12-slim` 镜像。

服务器主要端口：

| 端口 | 服务 | 用途 |
|---|---|---|
| `4000` | LiteLLM | 网关 API 和 LiteLLM UI |
| `3000` | Langfuse | trace 和审计后台 |
| `8090` | quota UI/API | 本地用量统计页面和 JSON API |

员工端配置：

```text
Codex base_url: http://服务器IP:4000/v1
Claude Code base_url: http://服务器IP:4000
api_key: LiteLLM virtual key
```

组长测试服务器示例：

```text
SSH: ssh deploy@10.240.13.12
LiteLLM UI: http://10.240.13.12:4000/ui
Langfuse: http://10.240.13.12:3000
Quota UI: http://10.240.13.12:8090
Codex base_url: http://10.240.13.12:4000/v1
Claude Code base_url: http://10.240.13.12:4000
```

服务器 `.env` 中建议使用：

```bash
NEXTAUTH_URL=http://10.240.13.12:3000
LANGFUSE_HOST=http://langfuse-web:3000
```

注意：LiteLLM virtual key 存在 LiteLLM 的 Postgres 数据库里。如果测试服务器是全新数据库，本地创建过的 virtual key 不会自动存在，需要在服务器 LiteLLM UI 重新创建；如果必须沿用本地 key，则需要迁移 LiteLLM Postgres 数据。

### 测试服务器部署步骤

1. 登录服务器：

```bash
ssh deploy@10.240.13.12
```

2. 拉取代码：

```bash
git clone -b 02 https://github.com/uestcmmd0001/apigateway.git
cd apigateway
```

如果服务器上已经 clone 过：

```bash
cd apigateway
git fetch origin
git checkout 02
git pull origin 02
```

3. 创建服务器 `.env`：

```bash
cp .env.example .env
vim .env
```

重点确认：

```bash
NEXTAUTH_URL=http://10.240.13.12:3000
LANGFUSE_HOST=http://langfuse-web:3000
ZHONGZHUAN_API_KEY=你的中转站key
ZHONGZHUAN_API_BASE=https://ai.lt4net.org/v1
ANTHROPIC_API_KEY=你的Claude中转key
ANTHROPIC_API_BASE=https://ai.lt4net.org/
DASHSCOPE_API_KEY=你的千问key
LITELLM_MASTER_KEY=服务器管理员master key
```

4. 启动 LiteLLM + Langfuse：

```bash
docker compose up -d
```

5. 检查服务：

```bash
docker compose ps
curl -i http://localhost:4000/health/liveliness
docker compose logs litellm --tail 80
```

6. 启动 quota 页面/API：

```bash
nohup python3 scripts/serve_quota_ui.py --host 0.0.0.0 --port 8090 > quota-ui.log 2>&1 &
```

7. 打开后台：

```text
LiteLLM UI: http://10.240.13.12:4000/ui
Langfuse: http://10.240.13.12:3000
Quota UI: http://10.240.13.12:8090
```
