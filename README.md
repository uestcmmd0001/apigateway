# 大模型网关 P0 工程

本目录用于搭建 LiteLLM Proxy + Langfuse 的大模型网关 PoC。

当前目标：

- 用 LiteLLM Proxy 提供统一 OpenAI-compatible API。
- 用 LiteLLM virtual key 区分员工、团队、业务系统。
- 用 Langfuse 记录请求、响应、token、成本、延迟和错误。
- 用本地控制面完成账号登录、virtual key 发放和员工自助查看。
- 先完成服务端最小闭环，不改 LiteLLM 和 Langfuse 源码。

## 目录结构

```text
apigateway/
  README.md
  docker-compose.yml
  .env.example
  config/
    litellm_config.yaml
  control-plane/
    app/main.py
  scripts/
    test_openai_compatible.sh
    run_parallel_tasks.py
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

## 快速启动

1. 复制环境变量文件：

```bash
cp .env.example .env
```

2. 修改 `.env`，至少填写：

```bash
ZHONGZHUAN_API_KEY=
ZHONGZHUAN_API_BASE=
DASHSCOPE_API_KEY=
LITELLM_MASTER_KEY=
CONTROL_PLANE_SESSION_SECRET=
LANGFUSE_INIT_PROJECT_PUBLIC_KEY=
LANGFUSE_INIT_PROJECT_SECRET_KEY=
LANGFUSE_INIT_USER_EMAIL=
LANGFUSE_INIT_USER_PASSWORD=
```

3. 启动服务：

```bash
docker compose up -d --build
```

4. 查看服务：

```text
LiteLLM Proxy: http://localhost:4000
LiteLLM Admin UI: http://localhost:4000/ui
Langfuse Web: http://localhost:3000
Local Control Plane: http://localhost:8080
```

5. 登录本地控制面：

```text
http://localhost:8080
```

默认本地账号：

```text
alice / alice123
```

登录后点击“创建 virtual key”，控制面会调用 LiteLLM `/key/generate`，为 `employee-001` 创建绑定的 virtual key。

6. 测试单次调用：

```bash
./scripts/test_openai_compatible.sh
```

也可以指定从控制面复制出来的 virtual key：

```bash
API_KEY="sk-..." MODEL="company-fast" ./scripts/test_openai_compatible.sh
```

7. 测试三个 AI 任务并行：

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
- 本地控制面能登录、生成 virtual key、展示员工身份和后台入口。
- `run_parallel_tasks.py` 能使用同一个 virtual key 并行完成 3 个 AI 任务。
