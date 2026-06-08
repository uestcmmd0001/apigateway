#!/usr/bin/env python3
import argparse
import html
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import List, Optional
from urllib.parse import parse_qs, urlparse


DEFAULT_DB = Path("data/quota_usage.sqlite")
DEFAULT_CONFIG = Path("config/quota_config.yaml")


def int_cell(value) -> int:
    return int(value or 0)


def fmt_int(value) -> str:
    return f"{int_cell(value):,}"


def load_quota_config(path: Path) -> dict:
    config = {"groups": {}, "model_groups": {}, "user_group_quotas": {}}
    if not path.exists():
        return config
    section = ""
    current_group = ""
    current_user = ""
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if ":" not in line:
            continue
        key, value = [part.strip() for part in line.split(":", 1)]
        value = value.strip('"')
        if indent == 0:
            if value == "":
                section = key
            elif key == "enforcement_enabled":
                config[key] = value.lower() == "true"
            elif key == "default_daily_token_limit":
                config[key] = int(value)
            else:
                config[key] = value
        elif section == "groups":
            if indent == 2:
                current_group = key
                config["groups"][current_group] = {}
            elif indent == 4 and current_group:
                config["groups"][current_group][key] = int(value)
        elif section == "model_groups" and indent == 2:
            config["model_groups"][key] = value
        elif section == "user_group_quotas":
            if indent == 2:
                current_user = key
                config["user_group_quotas"][current_user] = {}
            elif indent == 4 and current_user:
                config["user_group_quotas"][current_user][key] = int(value)
    return config


def today() -> str:
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def daily_limit(config: dict, caller_id: str, model_group: str) -> Optional[int]:
    user_limits = (config.get("user_group_quotas") or {}).get(caller_id) or {}
    if model_group in user_limits:
        return int(user_limits[model_group])
    group_config = (config.get("groups") or {}).get(model_group) or {}
    if "daily_token_limit" in group_config:
        return int(group_config["daily_token_limit"])
    if "default_daily_token_limit" in config:
        return int(config["default_daily_token_limit"])
    return None


def query_all(db_path: Path, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def query_one(db_path: Path, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
    rows = query_all(db_path, sql, params)
    return rows[0] if rows else None


def table(headers: List[str], rows: List[List[str]], empty_colspan: int) -> str:
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    if not body:
        body = f'<tr><td colspan="{empty_colspan}" class="muted">暂无数据</td></tr>'
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def render(db_path: Path, config_path: Path, day: str, caller_id: str) -> str:
    summary = build_summary(db_path, config_path, day, caller_id)
    config = summary["config"]
    total_summary = summary["total"]
    requests = total_summary["requests"]
    tokens = total_summary["total_tokens"]
    failures = total_summary["failures"]
    group_rows = summary["groups"]
    model_rows = summary["models"]
    user_rows = summary["users"]
    failure_rows = summary["failures"]
    remaining_items = summary["remaining"]

    remaining_rows = [
        [
            f'<span class="mono">{html.escape(item["model_group"])}</span>',
            fmt_int(item["used"]),
            "" if item["limit"] is None else fmt_int(item["limit"]),
            "" if item["remaining"] is None else fmt_int(item["remaining"]),
            f'<div class="bar"><span style="width:{item["percent"]}%"></span></div>',
        ]
        for item in remaining_items
    ]

    db_notice = ""
    if not db_path.exists():
        db_notice = f'<section class="panel"><h2>暂无数据</h2><p class="muted">没有找到 {html.escape(str(db_path))}。先调用一次模型，quota hook 会生成 usage 表。</p></section>'

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Quota 用量监控</title>
  <style>
    :root {{ --bg:#f7f8fb; --panel:#fff; --line:#dfe4ec; --text:#1e2733; --muted:#647084; --accent:#0f766e; --code:#f1f5f9; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; background:var(--bg); color:var(--text); line-height:1.5; }}
    main {{ width:min(1120px, calc(100vw - 32px)); margin:32px auto; }}
    header {{ display:flex; justify-content:space-between; align-items:flex-start; gap:16px; margin-bottom:18px; }}
    h1 {{ margin:0; font-size:24px; letter-spacing:0; }}
    h2 {{ margin:0 0 14px; font-size:17px; letter-spacing:0; }}
    .panel {{ background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:18px; margin-bottom:16px; box-shadow:0 8px 28px rgba(15,23,42,.05); }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:16px; }}
    .metric strong {{ display:block; font-size:24px; }}
    .muted {{ color:var(--muted); }}
    .mono {{ font-family:ui-monospace,SFMono-Regular,Menlo,monospace; }}
    .row {{ display:flex; gap:10px; flex-wrap:wrap; align-items:center; }}
    input,button {{ border:1px solid var(--line); border-radius:6px; padding:9px 11px; font:inherit; }}
    button {{ border:0; background:var(--accent); color:#fff; cursor:pointer; }}
    .table-wrap {{ overflow-x:auto; }}
    table {{ width:100%; border-collapse:collapse; }}
    th,td {{ padding:10px 8px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }}
    th {{ color:var(--muted); font-size:13px; font-weight:600; }}
    .bar {{ min-width:150px; height:8px; border-radius:999px; background:#e2e8f0; overflow:hidden; }}
    .bar span {{ display:block; height:100%; background:var(--accent); }}
  </style>
</head>
<body>
<main>
  <header>
    <div>
      <h1>Quota 用量监控</h1>
      <p class="muted">读取 <span class="mono">{html.escape(str(db_path))}</span>，当前调用方：<span class="mono">{html.escape(caller_id)}</span></p>
    </div>
    <form class="row" method="get" action="/">
      <input name="day" value="{html.escape(day)}">
      <input name="caller_id" value="{html.escape(caller_id)}">
      <button type="submit">查看</button>
    </form>
  </header>
  {db_notice}
  <section class="grid">
    <div class="panel metric"><span class="muted">请求总数</span><strong>{fmt_int(requests)}</strong></div>
    <div class="panel metric"><span class="muted">成功请求</span><strong>{fmt_int(max(0, requests - failures))}</strong></div>
    <div class="panel metric"><span class="muted">总 token</span><strong>{fmt_int(tokens)}</strong></div>
    <div class="panel metric"><span class="muted">失败请求</span><strong>{fmt_int(failures)}</strong></div>
  </section>
  <section class="panel"><h2>当前调用方剩余额度</h2>{table(["模型组", "已用 token", "每日限额", "剩余 token", "使用进度"], remaining_rows, 5)}</section>
  <section class="panel"><h2>按模型组统计</h2>{table(["模型组", "请求数", "Prompt", "Completion", "Total", "失败"], [[f'<span class="mono">{html.escape(r["model_group"])}</span>', fmt_int(r["requests"]), fmt_int(r["prompt_tokens"]), fmt_int(r["completion_tokens"]), fmt_int(r["total_tokens"]), fmt_int(r["failures"])] for r in group_rows], 6)}</section>
  <section class="panel"><h2>按模型统计</h2>{table(["模型", "模型组", "请求数", "Prompt", "Completion", "Total", "失败"], [[f'<span class="mono">{html.escape(r["model"])}</span>', f'<span class="mono">{html.escape(r["model_group"])}</span>', fmt_int(r["requests"]), fmt_int(r["prompt_tokens"]), fmt_int(r["completion_tokens"]), fmt_int(r["total_tokens"]), fmt_int(r["failures"])] for r in model_rows], 7)}</section>
  <section class="panel"><h2>按调用方统计</h2>{table(["调用方", "请求数", "Prompt", "Completion", "Total", "失败"], [[f'<span class="mono">{html.escape(r["caller_id"])}</span>', fmt_int(r["requests"]), fmt_int(r["prompt_tokens"]), fmt_int(r["completion_tokens"]), fmt_int(r["total_tokens"]), fmt_int(r["failures"])] for r in user_rows], 6)}</section>
  <section class="panel"><h2>失败请求</h2>{table(["时间", "调用方", "模型", "模型组", "错误"], [[html.escape(r["created_at"]), f'<span class="mono">{html.escape(r["caller_id"])}</span>', f'<span class="mono">{html.escape(r["model"])}</span>', f'<span class="mono">{html.escape(r["model_group"])}</span>', html.escape(r["error"] or "")] for r in failure_rows], 5)}</section>
</main>
</body>
</html>"""


def build_summary(db_path: Path, config_path: Path, day: str, caller_id: str) -> dict:
    config = load_quota_config(config_path)
    total = query_one(
        db_path,
        """
        select count(*) as requests,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
        """,
        (day,),
    )
    requests = int_cell(total["requests"] if total else 0)
    tokens = int_cell(total["total_tokens"] if total else 0)
    failures = int_cell(total["failures"] if total else 0)

    group_rows = query_all(
        db_path,
        """
        select model_group, count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
         group by model_group
         order by total_tokens desc, requests desc
        """,
        (day,),
    )
    model_rows = query_all(
        db_path,
        """
        select model, model_group, count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
         group by model, model_group
         order by total_tokens desc, requests desc
        """,
        (day,),
    )
    user_rows = query_all(
        db_path,
        """
        select caller_id, count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
         group by caller_id
         order by total_tokens desc, requests desc
        """,
        (day,),
    )
    failure_rows = query_all(
        db_path,
        """
        select created_at, caller_id, model, model_group, error
          from quota_usage_events
         where day = ? and status = 'failure'
         order by id desc
         limit 20
        """,
        (day,),
    )

    groups = sorted(set((config.get("groups") or {}).keys()) | {row["model_group"] for row in group_rows})
    remaining_rows = []
    for group_name in groups:
        used_row = query_one(
            db_path,
            """
            select coalesce(sum(total_tokens), 0) as total_tokens
              from quota_usage_events
             where day = ? and caller_id = ? and model_group = ? and status = 'success'
            """,
            (day, caller_id, group_name),
        )
        used = int_cell(used_row["total_tokens"] if used_row else 0)
        limit = daily_limit(config, caller_id, group_name)
        remaining = None if limit is None else max(0, limit - used)
        percent = 0 if not limit else max(0, min(100, round((used / limit) * 100)))
        remaining_rows.append(
            {
                "model_group": group_name,
                "used": used,
                "limit": limit,
                "remaining": remaining,
                "percent": percent,
            }
        )

    return {
        "day": day,
        "caller_id": caller_id,
        "config": config,
        "total": {
            "requests": requests,
            "success_requests": max(0, requests - failures),
            "total_tokens": tokens,
            "failures": failures,
        },
        "remaining": remaining_rows,
        "groups": [dict(row) for row in group_rows],
        "models": [dict(row) for row in model_rows],
        "users": [dict(row) for row in user_rows],
        "failures": [dict(row) for row in failure_rows],
    }


class Handler(BaseHTTPRequestHandler):
    db_path = DEFAULT_DB
    config_path = DEFAULT_CONFIG

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        day = params.get("day", [today()])[0]
        caller_id = params.get("caller_id", ["employee-001"])[0]
        if parsed.path == "/api/summary":
            body = json.dumps(
                build_summary(self.db_path, self.config_path, day, caller_id),
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body = render(self.db_path, self.config_path, day, caller_id).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        print(f"[quota-ui] {self.address_string()} {fmt % args}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve local quota usage UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = parser.parse_args()

    Handler.db_path = Path(args.db)
    Handler.config_path = Path(args.config)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Quota UI: http://{args.host}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
