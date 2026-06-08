import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

try:
    import yaml
except Exception:
    yaml = None


APP_TITLE = "LLM Gateway Control Plane"
DB_PATH = Path(os.getenv("CONTROL_PLANE_DB_PATH", "data/control_plane.db"))
QUOTA_DB_PATH = Path(os.getenv("QUOTA_DB_PATH", "data/quota_usage.sqlite"))
QUOTA_CONFIG_PATH = Path(os.getenv("QUOTA_CONFIG_PATH", "config/quota_config.yaml"))
SESSION_SECRET = os.getenv("CONTROL_PLANE_SESSION_SECRET", "change-me-control-plane-session")
LITELLM_BASE_URL = os.getenv("LITELLM_BASE_URL", "http://localhost:4000").rstrip("/")
LITELLM_PUBLIC_BASE_URL = os.getenv("LITELLM_PUBLIC_BASE_URL", "http://localhost:4000").rstrip("/")
LANGFUSE_PUBLIC_URL = os.getenv("LANGFUSE_PUBLIC_URL", "http://localhost:3000").rstrip("/")
CONTROL_PLANE_ENV = os.getenv("CONTROL_PLANE_ENVIRONMENT", "dev")
DEFAULT_TEAM_ID = os.getenv("CONTROL_PLANE_DEFAULT_TEAM_ID", "gateway-p0")
DEFAULT_MODELS = os.getenv(
    "CONTROL_PLANE_DEFAULT_MODELS",
    "company-fast,qwen-plus,company-smart",
)
DEFAULT_MAX_BUDGET = os.getenv("CONTROL_PLANE_DEFAULT_MAX_BUDGET", "5")
DEFAULT_BUDGET_DURATION = os.getenv("CONTROL_PLANE_DEFAULT_BUDGET_DURATION", "30d")
DEFAULT_RPM_LIMIT = os.getenv("CONTROL_PLANE_DEFAULT_RPM_LIMIT", "60")
DEFAULT_TPM_LIMIT = os.getenv("CONTROL_PLANE_DEFAULT_TPM_LIMIT", "60000")
COOKIE_NAME = "gateway_session"

app = FastAPI(title=APP_TITLE)


def now() -> int:
    return int(time.time())


def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def execute(sql: str, params: tuple[Any, ...] = ()) -> None:
    with db() as conn:
        conn.execute(sql, params)
        conn.commit()


def query_one(sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    with db() as conn:
        return conn.execute(sql, params).fetchone()


def query_all(sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    with db() as conn:
        return conn.execute(sql, params).fetchall()


def password_hash(password: str) -> str:
    salt = secrets.token_hex(16)
    iterations = 180_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, raw_iterations, salt, digest = stored.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        check = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode(),
            salt.encode(),
            int(raw_iterations),
        ).hex()
        return hmac.compare_digest(check, digest)
    except Exception:
        return False


def sign(value: str) -> str:
    return hmac.new(SESSION_SECRET.encode(), value.encode(), hashlib.sha256).hexdigest()


def encode_session(username: str) -> str:
    payload = json.dumps({"username": username, "iat": now()}, separators=(",", ":"))
    encoded = base64.urlsafe_b64encode(payload.encode()).decode()
    return f"{encoded}.{sign(encoded)}"


def decode_session(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    encoded, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(sign(encoded), signature):
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(encoded.encode()).decode())
        return str(payload.get("username") or "")
    except Exception:
        return None


def current_user(request: Request) -> sqlite3.Row | None:
    username = decode_session(request.cookies.get(COOKIE_NAME))
    if not username:
        return None
    return query_one("select * from users where username = ?", (username,))


def mask_key(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 14:
        return value[:4] + "..."
    return f"{value[:8]}...{value[-6:]}"


def parse_models(value: str) -> list[str]:
    return [item.strip() for item in value.replace(";", ",").replace("|", ",").split(",") if item.strip()]


def int_cell(value: Any) -> int:
    return int(value or 0)


def fmt_int(value: Any) -> str:
    return f"{int_cell(value):,}"


def quota_db_exists() -> bool:
    return QUOTA_DB_PATH.exists()


def quota_db() -> sqlite3.Connection:
    conn = sqlite3.connect(QUOTA_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def quota_query_all(sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    if not quota_db_exists():
        return []
    with quota_db() as conn:
        return conn.execute(sql, params).fetchall()


def quota_query_one(sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    if not quota_db_exists():
        return None
    with quota_db() as conn:
        return conn.execute(sql, params).fetchone()


def load_quota_config() -> dict[str, Any]:
    if not QUOTA_CONFIG_PATH.exists():
        return {}
    if yaml is None:
        return load_quota_config_without_yaml(QUOTA_CONFIG_PATH)
    with QUOTA_CONFIG_PATH.open("r", encoding="utf-8") as fp:
        loaded = yaml.safe_load(fp) or {}
    return loaded if isinstance(loaded, dict) else {}


def load_quota_config_without_yaml(path: Path) -> dict[str, Any]:
    config: dict[str, Any] = {"groups": {}, "model_groups": {}, "user_group_quotas": {}}
    section = ""
    current_group = ""
    current_user = ""
    with path.open("r", encoding="utf-8") as fp:
        for raw_line in fp:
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


def quota_today(config: dict[str, Any]) -> str:
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(str(config.get("timezone") or "Asia/Shanghai"))).date().isoformat()
    except Exception:
        return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def quota_daily_limit(config: dict[str, Any], caller_id: str, model_group: str) -> int | None:
    user_group_quotas = config.get("user_group_quotas") or {}
    if isinstance(user_group_quotas, dict):
        user_limits = user_group_quotas.get(caller_id) or {}
        if isinstance(user_limits, dict) and model_group in user_limits:
            return int(user_limits[model_group])

    groups = config.get("groups") or {}
    if isinstance(groups, dict):
        group_config = groups.get(model_group) or {}
        if isinstance(group_config, dict) and "daily_token_limit" in group_config:
            return int(group_config["daily_token_limit"])

    if "default_daily_token_limit" in config:
        return int(config["default_daily_token_limit"])
    return None


def progress_width(used: int, limit: int | None) -> int:
    if not limit:
        return 0
    return max(0, min(100, round((used / limit) * 100)))


def seed_users() -> None:
    raw_users = os.getenv(
        "CONTROL_PLANE_USERS",
        "alice:alice123:employee-001:Alice:company-fast|qwen-plus|company-smart",
    )
    for item in [part.strip() for part in raw_users.split(",") if part.strip()]:
        fields = item.split(":")
        if len(fields) < 4:
            continue
        username, password, employee_id, display_name = fields[:4]
        models = fields[4] if len(fields) > 4 and fields[4] else DEFAULT_MODELS
        existing = query_one("select username from users where username = ?", (username,))
        if existing:
            execute(
                """
                update users
                   set employee_id = ?, display_name = ?, team_id = ?, models = ?
                 where username = ?
                """,
                (employee_id, display_name, DEFAULT_TEAM_ID, models, username),
            )
        else:
            execute(
                """
                insert into users (
                    username, password_hash, employee_id, display_name, team_id,
                    models, max_budget, budget_duration, rpm_limit, tpm_limit, created_at
                )
                values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    username,
                    password_hash(password),
                    employee_id,
                    display_name,
                    DEFAULT_TEAM_ID,
                    models,
                    DEFAULT_MAX_BUDGET,
                    DEFAULT_BUDGET_DURATION,
                    DEFAULT_RPM_LIMIT,
                    DEFAULT_TPM_LIMIT,
                    now(),
                ),
            )


def audit(actor: str, action: str, target: str, detail: dict[str, Any] | None = None) -> None:
    execute(
        "insert into audit_logs (actor, action, target, detail, created_at) values (?, ?, ?, ?, ?)",
        (actor, action, target, json.dumps(detail or {}, ensure_ascii=False), now()),
    )


def init_db() -> None:
    execute(
        """
        create table if not exists users (
            username text primary key,
            password_hash text not null,
            employee_id text not null,
            display_name text not null,
            team_id text not null,
            models text not null,
            max_budget text,
            budget_duration text,
            rpm_limit text,
            tpm_limit text,
            created_at integer not null
        )
        """
    )
    execute(
        """
        create table if not exists virtual_keys (
            username text primary key,
            key_alias text not null,
            virtual_key text not null,
            models text not null,
            max_budget text,
            budget_duration text,
            rpm_limit text,
            tpm_limit text,
            created_at integer not null,
            last_synced_at integer not null
        )
        """
    )
    execute(
        """
        create table if not exists audit_logs (
            id integer primary key autoincrement,
            actor text not null,
            action text not null,
            target text not null,
            detail text not null,
            created_at integer not null
        )
        """
    )
    seed_users()


@app.on_event("startup")
def startup() -> None:
    init_db()


def page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f7f8fb;
      --panel: #ffffff;
      --line: #dfe4ec;
      --text: #1e2733;
      --muted: #647084;
      --accent: #0f766e;
      --accent-strong: #0b5f59;
      --danger: #b42318;
      --code: #f1f5f9;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    main {{
      width: min(1040px, calc(100vw - 32px));
      margin: 32px auto;
    }}
    header {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 20px;
    }}
    h1 {{ margin: 0; font-size: 24px; letter-spacing: 0; }}
    h2 {{ margin: 0 0 14px; font-size: 17px; letter-spacing: 0; }}
    .panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 20px;
      margin-bottom: 16px;
      box-shadow: 0 8px 28px rgba(15, 23, 42, 0.05);
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 16px;
    }}
    label {{ display: block; font-size: 13px; color: var(--muted); margin-bottom: 6px; }}
    input, textarea {{
      width: 100%;
      border: 1px solid var(--line);
      border-radius: 6px;
      padding: 10px 12px;
      font: inherit;
      background: #fff;
      color: var(--text);
    }}
    textarea {{ min-height: 88px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
    button, .button {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      border: 0;
      border-radius: 6px;
      padding: 10px 14px;
      background: var(--accent);
      color: #fff;
      font: inherit;
      text-decoration: none;
      cursor: pointer;
      min-height: 40px;
    }}
    button:hover, .button:hover {{ background: var(--accent-strong); }}
    .button.secondary {{ background: #334155; }}
    .button.secondary:hover {{ background: #1f2937; }}
    .button.light {{ background: #e2e8f0; color: #1f2937; }}
    .button.light:hover {{ background: #cbd5e1; }}
    .row {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
    .muted {{ color: var(--muted); }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
    .pill {{
      display: inline-flex;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 4px 9px;
      background: #f8fafc;
      margin: 0 6px 6px 0;
      font-size: 13px;
    }}
    .error {{ color: var(--danger); }}
    .metric {{ display: grid; gap: 4px; }}
    .metric strong {{ font-size: 24px; line-height: 1.2; }}
    .bar {{
      height: 8px;
      width: 100%;
      border-radius: 999px;
      background: #e2e8f0;
      overflow: hidden;
    }}
    .bar > span {{
      display: block;
      height: 100%;
      width: 0;
      background: var(--accent);
    }}
    .table-wrap {{ overflow-x: auto; }}
    .nav {{ margin-top: 10px; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ padding: 10px 8px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; }}
    th {{ font-size: 13px; color: var(--muted); font-weight: 600; }}
    code {{
      display: block;
      overflow-x: auto;
      background: var(--code);
      border-radius: 6px;
      padding: 12px;
      white-space: pre;
    }}
  </style>
</head>
<body>
  <main>{body}</main>
</body>
</html>"""
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/")
def index(request: Request) -> RedirectResponse:
    if current_user(request):
        return RedirectResponse("/dashboard", status_code=303)
    return RedirectResponse("/login", status_code=303)


@app.get("/login")
def login_page(error: str = "") -> HTMLResponse:
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return page(
        "登录 - LLM Gateway",
        f"""
<section class="panel" style="max-width: 460px; margin: 80px auto;">
  <h1>LLM Gateway</h1>
  <p class="muted">本地第一版控制面：登录后查看或生成与员工 ID 绑定的 virtual key。</p>
  {error_html}
  <form method="post" action="/login">
    <label for="username">账号</label>
    <input id="username" name="username" autocomplete="username" required>
    <div style="height: 12px;"></div>
    <label for="password">密码</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required>
    <div style="height: 16px;"></div>
    <button type="submit">登录</button>
  </form>
  <p class="muted">默认本地账号见 <span class="mono">CONTROL_PLANE_USERS</span>。</p>
</section>
""",
    )


@app.post("/login")
def login(username: str = Form(...), password: str = Form(...)) -> RedirectResponse:
    user = query_one("select * from users where username = ?", (username,))
    if not user or not verify_password(password, user["password_hash"]):
        return RedirectResponse("/login?error=账号或密码不正确", status_code=303)
    audit(username, "login", username)
    response = RedirectResponse("/dashboard", status_code=303)
    response.set_cookie(COOKIE_NAME, encode_session(username), httponly=True, samesite="lax")
    return response


@app.post("/logout")
def logout() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_NAME)
    return response


async def generate_litellm_key(user: sqlite3.Row, rotate: bool) -> tuple[bool, str]:
    existing = query_one("select * from virtual_keys where username = ?", (user["username"],))
    if existing and not rotate:
        return False, existing["virtual_key"]

    master_key = os.getenv("LITELLM_MASTER_KEY", "")
    if not master_key:
        raise RuntimeError("Missing LITELLM_MASTER_KEY")

    models = parse_models(user["models"])
    key_alias = f"user-{user['employee_id']}-{CONTROL_PLANE_ENV}"
    payload: dict[str, Any] = {
        "key_alias": key_alias,
        "user_id": user["employee_id"],
        "team_id": user["team_id"],
        "models": models,
        "metadata": {
            "identity_type": "user",
            "identity_id": user["employee_id"],
            "display_name": user["display_name"],
            "environment": CONTROL_PLANE_ENV,
            "source": "control-plane",
            "mapping_strategy": "fixed_identity_to_virtual_key",
        },
    }
    if user["max_budget"]:
        payload["max_budget"] = float(user["max_budget"])
    if user["budget_duration"]:
        payload["budget_duration"] = user["budget_duration"]
    if user["rpm_limit"]:
        payload["rpm_limit"] = int(user["rpm_limit"])
    if user["tpm_limit"]:
        payload["tpm_limit"] = int(user["tpm_limit"])

    async with httpx.AsyncClient(timeout=60) as client:
        response = await client.post(
            f"{LITELLM_BASE_URL}/key/generate",
            headers={
                "Authorization": f"Bearer {master_key}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
    if response.status_code >= 400:
        raise RuntimeError(f"LiteLLM /key/generate failed: {response.status_code} {response.text}")
    data = response.json()
    virtual_key = data.get("key")
    if not virtual_key:
        raise RuntimeError(f"LiteLLM did not return a virtual key: {data}")

    execute(
        """
        insert into virtual_keys (
            username, key_alias, virtual_key, models, max_budget, budget_duration,
            rpm_limit, tpm_limit, created_at, last_synced_at
        )
        values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        on conflict(username) do update set
            key_alias = excluded.key_alias,
            virtual_key = excluded.virtual_key,
            models = excluded.models,
            max_budget = excluded.max_budget,
            budget_duration = excluded.budget_duration,
            rpm_limit = excluded.rpm_limit,
            tpm_limit = excluded.tpm_limit,
            last_synced_at = excluded.last_synced_at
        """,
        (
            user["username"],
            key_alias,
            virtual_key,
            ",".join(models),
            user["max_budget"],
            user["budget_duration"],
            user["rpm_limit"],
            user["tpm_limit"],
            now(),
            now(),
        ),
    )
    audit(user["username"], "generate_virtual_key", key_alias, {"rotate": rotate, "models": models})
    return True, virtual_key


@app.post("/keys/generate")
async def generate_key(request: Request, rotate: str = Form("")) -> HTMLResponse | RedirectResponse:
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    try:
        await generate_litellm_key(user, rotate == "true")
        return RedirectResponse("/dashboard?notice=virtual key 已就绪", status_code=303)
    except Exception as exc:
        return dashboard(request, error=str(exc))


@app.get("/dashboard")
def dashboard(request: Request, notice: str = "", error: str = "") -> HTMLResponse | RedirectResponse:
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)
    key = query_one("select * from virtual_keys where username = ?", (user["username"],))
    audits = query_all(
        "select * from audit_logs where actor = ? order by id desc limit 8",
        (user["username"],),
    )
    model_pills = "".join(f'<span class="pill">{html.escape(model)}</span>' for model in parse_models(user["models"]))
    key_block = ""
    if key:
        key_value = html.escape(key["virtual_key"])
        curl = f"""curl {LITELLM_PUBLIC_BASE_URL}/v1/chat/completions \\
  -H "Authorization: Bearer {key['virtual_key']}" \\
  -H "Content-Type: application/json" \\
  -d '{{"model":"company-fast","messages":[{{"role":"user","content":"gateway ok"}}]}}'"""
        key_block = f"""
<div class="panel">
  <h2>Virtual Key</h2>
  <p class="muted">Key alias：<span class="mono">{html.escape(key["key_alias"])}</span></p>
  <label>完整 key（本地第一版展示；生产环境应只展示一次）</label>
  <textarea readonly>{key_value}</textarea>
  <p class="muted">遮罩展示：<span class="mono">{html.escape(mask_key(key["virtual_key"]))}</span></p>
  <form class="row" method="post" action="/keys/generate">
    <input type="hidden" name="rotate" value="true">
    <button type="submit">重新生成 key</button>
    <a class="button light" href="/api/me">查看 JSON</a>
  </form>
</div>
<div class="panel">
  <h2>调用示例</h2>
  <code>{html.escape(curl)}</code>
</div>
"""
    else:
        key_block = """
<div class="panel">
  <h2>Virtual Key</h2>
  <p class="muted">当前账号还没有 virtual key。点击下方按钮后，控制面会调用 LiteLLM /key/generate 创建并绑定到当前员工 ID。</p>
  <form method="post" action="/keys/generate">
    <button type="submit">创建 virtual key</button>
  </form>
</div>
"""
    notice_html = f'<p class="muted">{html.escape(notice)}</p>' if notice else ""
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    audit_rows = "".join(
        f"<tr><td>{row['id']}</td><td>{html.escape(row['action'])}</td><td>{html.escape(row['target'])}</td><td>{row['created_at']}</td></tr>"
        for row in audits
    ) or '<tr><td colspan="4" class="muted">暂无审计记录</td></tr>'
    body = f"""
<header>
  <div>
    <h1>LLM Gateway 本地控制面</h1>
    <p class="muted">员工入口用于本地第一版验证，模型、预算和审计仍由 LiteLLM 与 Langfuse 承担。</p>
  </div>
  <form method="post" action="/logout"><button class="secondary" type="submit">退出</button></form>
</header>
{notice_html}
{error_html}
<section class="grid">
  <div class="panel">
    <h2>身份</h2>
    <p>账号：<span class="mono">{html.escape(user["username"])}</span></p>
    <p>员工 ID：<span class="mono">{html.escape(user["employee_id"])}</span></p>
    <p>显示名：{html.escape(user["display_name"])}</p>
    <p>团队：<span class="mono">{html.escape(user["team_id"])}</span></p>
  </div>
  <div class="panel">
    <h2>授权模型</h2>
    <div>{model_pills}</div>
    <p class="muted">预算：{html.escape(str(user["max_budget"]))} / {html.escape(str(user["budget_duration"]))}</p>
    <p class="muted">RPM：{html.escape(str(user["rpm_limit"]))}，TPM：{html.escape(str(user["tpm_limit"]))}</p>
  </div>
  <div class="panel">
    <h2>后台入口</h2>
    <p class="row">
      <a class="button" href="{html.escape(LITELLM_PUBLIC_BASE_URL)}/ui" target="_blank">LiteLLM UI</a>
      <a class="button secondary" href="{html.escape(LANGFUSE_PUBLIC_URL)}" target="_blank">Langfuse</a>
      <a class="button light" href="/admin/quota">Quota 用量</a>
    </p>
  </div>
</section>
{key_block}
<section class="panel">
  <h2>本地审计</h2>
  <table>
    <thead><tr><th>ID</th><th>动作</th><th>目标</th><th>时间戳</th></tr></thead>
    <tbody>{audit_rows}</tbody>
  </table>
</section>
"""
    return page("LLM Gateway 控制面", body)


@app.get("/admin/quota")
def quota_admin(request: Request, day: str = "") -> HTMLResponse | RedirectResponse:
    user = current_user(request)
    if not user:
        return RedirectResponse("/login", status_code=303)

    config = load_quota_config()
    selected_day = day.strip() or quota_today(config)
    db_message = ""
    if not quota_db_exists():
        db_message = f"""
<section class="panel">
  <h2>暂无 quota 数据</h2>
  <p class="muted">还没有找到 <span class="mono">{html.escape(str(QUOTA_DB_PATH))}</span>。先重启 LiteLLM 并调用一次模型，hook 会自动生成 usage 表。</p>
</section>
"""

    total = quota_query_one(
        """
        select count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
        """,
        (selected_day,),
    )
    total_requests = int_cell(total["requests"] if total else 0)
    total_tokens = int_cell(total["total_tokens"] if total else 0)
    total_failures = int_cell(total["failures"] if total else 0)
    success_requests = max(0, total_requests - total_failures)

    group_rows = quota_query_all(
        """
        select model_group,
               count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
         group by model_group
         order by total_tokens desc, requests desc
        """,
        (selected_day,),
    )
    model_rows = quota_query_all(
        """
        select model,
               model_group,
               count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
         group by model, model_group
         order by total_tokens desc, requests desc
        """,
        (selected_day,),
    )
    user_rows = quota_query_all(
        """
        select caller_id,
               count(*) as requests,
               coalesce(sum(prompt_tokens), 0) as prompt_tokens,
               coalesce(sum(completion_tokens), 0) as completion_tokens,
               coalesce(sum(total_tokens), 0) as total_tokens,
               coalesce(sum(case when status = 'failure' then 1 else 0 end), 0) as failures
          from quota_usage_events
         where day = ?
         group by caller_id
         order by total_tokens desc, requests desc
        """,
        (selected_day,),
    )
    failure_rows = quota_query_all(
        """
        select created_at, caller_id, model, model_group, error
          from quota_usage_events
         where day = ? and status = 'failure'
         order by id desc
         limit 20
        """,
        (selected_day,),
    )

    config_groups = config.get("groups") or {}
    configured_group_names = list(config_groups.keys()) if isinstance(config_groups, dict) else []
    seen_group_names = [row["model_group"] for row in group_rows]
    group_names = sorted(set(configured_group_names + seen_group_names))

    remaining_rows = []
    for group_name in group_names:
        used_row = quota_query_one(
            """
            select coalesce(sum(total_tokens), 0) as total_tokens
              from quota_usage_events
             where day = ? and caller_id = ? and model_group = ? and status = 'success'
            """,
            (selected_day, user["employee_id"], group_name),
        )
        used = int_cell(used_row["total_tokens"] if used_row else 0)
        limit = quota_daily_limit(config, user["employee_id"], group_name)
        remaining = "" if limit is None else fmt_int(max(0, limit - used))
        width = progress_width(used, limit)
        remaining_rows.append(
            f"""
<tr>
  <td><span class="mono">{html.escape(group_name)}</span></td>
  <td>{fmt_int(used)}</td>
  <td>{"" if limit is None else fmt_int(limit)}</td>
  <td>{remaining}</td>
  <td style="min-width: 160px;"><div class="bar"><span style="width: {width}%;"></span></div></td>
</tr>
"""
        )

    def empty_row(colspan: int) -> str:
        return f'<tr><td colspan="{colspan}" class="muted">暂无数据</td></tr>'

    group_table_rows = "".join(
        f"""
<tr>
  <td><span class="mono">{html.escape(row["model_group"])}</span></td>
  <td>{fmt_int(row["requests"])}</td>
  <td>{fmt_int(row["prompt_tokens"])}</td>
  <td>{fmt_int(row["completion_tokens"])}</td>
  <td>{fmt_int(row["total_tokens"])}</td>
  <td>{fmt_int(row["failures"])}</td>
</tr>
"""
        for row in group_rows
    ) or empty_row(6)
    model_table_rows = "".join(
        f"""
<tr>
  <td><span class="mono">{html.escape(row["model"])}</span></td>
  <td><span class="mono">{html.escape(row["model_group"])}</span></td>
  <td>{fmt_int(row["requests"])}</td>
  <td>{fmt_int(row["prompt_tokens"])}</td>
  <td>{fmt_int(row["completion_tokens"])}</td>
  <td>{fmt_int(row["total_tokens"])}</td>
  <td>{fmt_int(row["failures"])}</td>
</tr>
"""
        for row in model_rows
    ) or empty_row(7)
    user_table_rows = "".join(
        f"""
<tr>
  <td><span class="mono">{html.escape(row["caller_id"])}</span></td>
  <td>{fmt_int(row["requests"])}</td>
  <td>{fmt_int(row["prompt_tokens"])}</td>
  <td>{fmt_int(row["completion_tokens"])}</td>
  <td>{fmt_int(row["total_tokens"])}</td>
  <td>{fmt_int(row["failures"])}</td>
</tr>
"""
        for row in user_rows
    ) or empty_row(6)
    failure_table_rows = "".join(
        f"""
<tr>
  <td>{html.escape(row["created_at"])}</td>
  <td><span class="mono">{html.escape(row["caller_id"])}</span></td>
  <td><span class="mono">{html.escape(row["model"])}</span></td>
  <td><span class="mono">{html.escape(row["model_group"])}</span></td>
  <td>{html.escape(row["error"] or "")}</td>
</tr>
"""
        for row in failure_rows
    ) or empty_row(5)

    body = f"""
<header>
  <div>
    <h1>Quota 用量监控</h1>
    <p class="muted">按模型、模型组和员工查看今日 token 使用情况。当前登录：<span class="mono">{html.escape(user["employee_id"])}</span></p>
    <p class="nav row">
      <a class="button light" href="/dashboard">返回控制面</a>
      <a class="button" href="{html.escape(LITELLM_PUBLIC_BASE_URL)}/ui" target="_blank">LiteLLM UI</a>
      <a class="button secondary" href="{html.escape(LANGFUSE_PUBLIC_URL)}" target="_blank">Langfuse</a>
    </p>
  </div>
  <form method="post" action="/logout"><button class="secondary" type="submit">退出</button></form>
</header>
<section class="panel">
  <form class="row" method="get" action="/admin/quota">
    <label for="day" style="margin: 0;">日期</label>
    <input id="day" name="day" value="{html.escape(selected_day)}" style="max-width: 180px;">
    <button type="submit">查看</button>
  </form>
</section>
{db_message}
<section class="grid">
  <div class="panel metric"><span class="muted">请求总数</span><strong>{fmt_int(total_requests)}</strong></div>
  <div class="panel metric"><span class="muted">成功请求</span><strong>{fmt_int(success_requests)}</strong></div>
  <div class="panel metric"><span class="muted">总 token</span><strong>{fmt_int(total_tokens)}</strong></div>
  <div class="panel metric"><span class="muted">失败请求</span><strong>{fmt_int(total_failures)}</strong></div>
</section>
<section class="panel">
  <h2>当前员工剩余额度</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>模型组</th><th>已用 token</th><th>每日限额</th><th>剩余 token</th><th>使用进度</th></tr></thead>
      <tbody>{"".join(remaining_rows) or empty_row(5)}</tbody>
    </table>
  </div>
</section>
<section class="panel">
  <h2>按模型组统计</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>模型组</th><th>请求数</th><th>Prompt</th><th>Completion</th><th>Total</th><th>失败</th></tr></thead>
      <tbody>{group_table_rows}</tbody>
    </table>
  </div>
</section>
<section class="panel">
  <h2>按模型统计</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>模型</th><th>模型组</th><th>请求数</th><th>Prompt</th><th>Completion</th><th>Total</th><th>失败</th></tr></thead>
      <tbody>{model_table_rows}</tbody>
    </table>
  </div>
</section>
<section class="panel">
  <h2>按员工统计</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>调用方</th><th>请求数</th><th>Prompt</th><th>Completion</th><th>Total</th><th>失败</th></tr></thead>
      <tbody>{user_table_rows}</tbody>
    </table>
  </div>
</section>
<section class="panel">
  <h2>失败请求</h2>
  <div class="table-wrap">
    <table>
      <thead><tr><th>时间</th><th>调用方</th><th>模型</th><th>模型组</th><th>错误</th></tr></thead>
      <tbody>{failure_table_rows}</tbody>
    </table>
  </div>
</section>
"""
    return page("Quota 用量监控", body)


@app.get("/api/me")
def api_me(request: Request) -> JSONResponse:
    user = current_user(request)
    if not user:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    key = query_one("select * from virtual_keys where username = ?", (user["username"],))
    return JSONResponse(
        {
            "username": user["username"],
            "employee_id": user["employee_id"],
            "display_name": user["display_name"],
            "team_id": user["team_id"],
            "models": parse_models(user["models"]),
            "virtual_key": key["virtual_key"] if key else None,
            "key_alias": key["key_alias"] if key else None,
            "litellm_base_url": f"{LITELLM_PUBLIC_BASE_URL}/v1",
            "langfuse_url": LANGFUSE_PUBLIC_URL,
        }
    )
