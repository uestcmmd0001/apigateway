#!/usr/bin/env python3
import argparse
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import yaml
except Exception:
    yaml = None  # type: ignore

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None  # type: ignore


DEFAULT_DB = Path("data/quota_usage.sqlite")
DEFAULT_CONFIG = Path("config/quota_config.yaml")


def load_config(path: Path) -> Dict[str, Any]:
    if yaml is None or not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fp:
        loaded = yaml.safe_load(fp) or {}
    return loaded if isinstance(loaded, dict) else {}


def today(config: Dict[str, Any]) -> str:
    tz_name = str(config.get("timezone") or "Asia/Shanghai")
    if ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name)).date().isoformat()
        except Exception:
            pass
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def connect(db_path: Path) -> sqlite3.Connection:
    if not db_path.exists():
        raise SystemExit(f"Usage database not found: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def print_table(headers: List[str], rows: Iterable[Tuple[Any, ...]]) -> None:
    rows = [tuple("" if value is None else str(value) for value in row) for row in rows]
    widths = [len(header) for header in headers]
    for row in rows:
        for idx, value in enumerate(row):
            widths[idx] = max(widths[idx], len(value))

    def fmt(values: Iterable[str]) -> str:
        return "  ".join(str(value).ljust(widths[idx]) for idx, value in enumerate(values))

    print(fmt(headers))
    print(fmt(["-" * width for width in widths]))
    for row in rows:
        print(fmt(row))


def daily_limit(config: Dict[str, Any], caller_id: str, model_group: str) -> Optional[int]:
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


def query_summary(conn: sqlite3.Connection, day: str, dimension: str) -> None:
    allowed = {
        "models": ("model", "Model"),
        "groups": ("model_group", "Group"),
        "users": ("caller_id", "Caller"),
    }
    column, label = allowed[dimension]
    rows = conn.execute(
        f"""
        SELECT {column}, COUNT(*) AS requests,
               COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
               COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
               COALESCE(SUM(total_tokens), 0) AS total_tokens,
               COALESCE(SUM(CASE WHEN status = 'failure' THEN 1 ELSE 0 END), 0) AS failures
        FROM quota_usage_events
        WHERE day = ?
        GROUP BY {column}
        ORDER BY total_tokens DESC, requests DESC
        """,
        (day,),
    ).fetchall()
    print_table(
        [label, "Requests", "Prompt", "Completion", "Total", "Failures"],
        [
            (
                row[0],
                row["requests"],
                row["prompt_tokens"],
                row["completion_tokens"],
                row["total_tokens"],
                row["failures"],
            )
            for row in rows
        ],
    )


def query_remaining(
    conn: sqlite3.Connection, config: Dict[str, Any], day: str, caller_id: str
) -> None:
    groups = sorted((config.get("groups") or {}).keys())
    if not groups:
        groups = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT model_group FROM quota_usage_events WHERE day = ?",
                (day,),
            ).fetchall()
        ]

    rows = []
    for group in groups:
        used = conn.execute(
            """
            SELECT COALESCE(SUM(total_tokens), 0)
            FROM quota_usage_events
            WHERE day = ? AND caller_id = ? AND model_group = ? AND status = 'success'
            """,
            (day, caller_id, group),
        ).fetchone()[0]
        limit = daily_limit(config, caller_id, group)
        remaining = "" if limit is None else max(0, int(limit) - int(used or 0))
        rows.append((group, used or 0, "" if limit is None else limit, remaining))

    print_table(["Group", "Used", "Limit", "Remaining"], rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Query LiteLLM quota usage.")
    parser.add_argument("command", choices=["models", "groups", "users", "remaining"])
    parser.add_argument("caller_id", nargs="?", help="Required for remaining.")
    parser.add_argument("--day", help="YYYY-MM-DD. Defaults to config timezone today.")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    args = parser.parse_args()

    config = load_config(Path(args.config))
    day = args.day or today(config)
    conn = connect(Path(args.db))

    print(f"Day: {day}")
    if args.command in {"models", "groups", "users"}:
        query_summary(conn, day, args.command)
    else:
        if not args.caller_id:
            raise SystemExit("caller_id is required for remaining")
        query_remaining(conn, config, day, args.caller_id)


if __name__ == "__main__":
    main()
