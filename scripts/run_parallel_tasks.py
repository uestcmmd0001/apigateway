#!/usr/bin/env python3
import concurrent.futures
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid


BASE_URL = os.getenv("BASE_URL", "http://localhost:4000/v1").rstrip("/")
API_KEY = os.getenv("API_KEY", "")
EMPLOYEE_ID = os.getenv("EMPLOYEE_ID", "employee-001")


TASKS = [
    {
        "task_type": "summary",
        "model": os.getenv("SUMMARY_MODEL", "company-fast"),
        "prompt": "请用三句话总结：企业内部 LLM 网关通过 virtual key 管理员工调用，真实 API key 只保存在网关侧。",
    },
    {
        "task_type": "diff_analysis",
        "model": os.getenv("DIFF_MODEL", "qwen-plus"),
        "prompt": "比较两个方案的差异：方案 A 使用真实 API key 分发给员工；方案 B 使用网关 virtual key。请输出三点差异。",
    },
    {
        "task_type": "risk_extract",
        "model": os.getenv("RISK_MODEL", "company-smart"),
        "prompt": "从企业 LLM 网关第一版中提取三个主要风险点，并给出每个风险的一句话缓解建议。",
    },
]


def call_task(task):
    request_id = str(uuid.uuid4())
    task_id = f"{task['task_type']}-{request_id[:8]}"
    payload = {
        "model": task["model"],
        "messages": [
            {"role": "system", "content": "你是一个简洁、准确的企业 AI 网关测试助手。"},
            {"role": "user", "content": task["prompt"]},
        ],
        "temperature": 0.2,
        "metadata": {
            "employee_id": EMPLOYEE_ID,
            "task_id": task_id,
            "task_type": task["task_type"],
            "request_id": request_id,
            "source": "parallel-task-test",
        },
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{BASE_URL}/chat/completions",
        data=data,
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    started = time.time()
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        latency_ms = int((time.time() - started) * 1000)
        content = (
            body.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )
        usage = body.get("usage", {})
        return {
            "ok": True,
            "task_id": task_id,
            "task_type": task["task_type"],
            "model": task["model"],
            "latency_ms": latency_ms,
            "usage": usage,
            "content": content,
        }
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        return {
            "ok": False,
            "task_id": task_id,
            "task_type": task["task_type"],
            "model": task["model"],
            "status": exc.code,
            "error": error_body,
        }
    except Exception as exc:
        return {
            "ok": False,
            "task_id": task_id,
            "task_type": task["task_type"],
            "model": task["model"],
            "error": str(exc),
        }


def main():
    if not API_KEY:
        print("Missing API_KEY. Use a LiteLLM virtual key from the control plane.", file=sys.stderr)
        return 1

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
        results = list(executor.map(call_task, TASKS))

    print(json.dumps(results, ensure_ascii=False, indent=2))

    failed = [result for result in results if not result["ok"]]
    if failed:
        print(f"\nFAILED: {len(failed)} task(s)", file=sys.stderr)
        return 1

    print("\nOK: 3 parallel AI tasks completed.")
    print("Next: open Langfuse and check traces by task_id / employee_id metadata.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
