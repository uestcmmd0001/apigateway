import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import yaml
from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover - Python 3.9+ normally has zoneinfo.
    ZoneInfo = None  # type: ignore


class QuotaGuard(CustomLogger):
    def __init__(self) -> None:
        self.config_path = Path(
            os.environ.get("QUOTA_CONFIG_PATH", "/app/config/quota_config.yaml")
        )
        self.db_path = Path(os.environ.get("QUOTA_DB_PATH", "/app/data/quota_usage.sqlite"))
        self.enforcement_override = os.environ.get("QUOTA_ENFORCEMENT_ENABLED")
        self._config_mtime: Optional[float] = None
        self._config: Dict[str, Any] = {}
        self._ensure_db()

    async def async_pre_call_hook(
        self,
        user_api_key_dict: Any,
        cache: Any,
        data: dict,
        call_type: str,
    ) -> dict:
        config = self._load_config()
        if not self._enforcement_enabled(config):
            return data

        model = str(data.get("model") or "unknown")
        group = self._model_group(config, model)
        caller = self._caller_identity(user_api_key_dict)
        limit = self._daily_limit(config, caller["caller_id"], group)

        if limit is None:
            return data

        used = self._used_tokens(self._today(config), caller["caller_id"], group)
        if used >= limit:
            raise HTTPException(
                status_code=429,
                detail=(
                    "Daily token quota exceeded: "
                    f"caller={caller['caller_id']}, group={group}, used={used}, limit={limit}"
                ),
            )
        return data

    async def async_post_call_success_hook(
        self,
        data: dict,
        user_api_key_dict: Any,
        response: Any,
    ) -> Any:
        config = self._load_config()
        model = str(data.get("model") or self._get(response, "model") or "unknown")
        group = self._model_group(config, model)
        caller = self._caller_identity(user_api_key_dict)
        usage = self._usage(response)
        self._insert_event(
            day=self._today(config),
            model=model,
            model_group=group,
            caller=caller,
            call_type=str(data.get("call_type") or "completion"),
            status="success",
            prompt_tokens=usage["prompt_tokens"],
            completion_tokens=usage["completion_tokens"],
            total_tokens=usage["total_tokens"],
            raw_usage=usage["raw_usage"],
            error=None,
        )
        return response

    async def async_post_call_failure_hook(
        self,
        request_data: dict,
        original_exception: Exception,
        user_api_key_dict: Any,
        traceback_str: Optional[str] = None,
    ) -> None:
        config = self._load_config()
        model = str(request_data.get("model") or "unknown")
        group = self._model_group(config, model)
        caller = self._caller_identity(user_api_key_dict)
        self._insert_event(
            day=self._today(config),
            model=model,
            model_group=group,
            caller=caller,
            call_type=str(request_data.get("call_type") or "completion"),
            status="failure",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            raw_usage={},
            error=str(original_exception),
        )

    def _ensure_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path, timeout=10) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS quota_usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    day TEXT NOT NULL,
                    model TEXT NOT NULL,
                    model_group TEXT NOT NULL,
                    caller_id TEXT NOT NULL,
                    user_id TEXT,
                    team_id TEXT,
                    key_alias TEXT,
                    api_key_hash TEXT,
                    call_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    raw_usage TEXT,
                    error TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_quota_day_group ON quota_usage_events(day, model_group)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_quota_day_caller_group ON quota_usage_events(day, caller_id, model_group)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_quota_day_model ON quota_usage_events(day, model)"
            )

    def _load_config(self) -> Dict[str, Any]:
        try:
            mtime = self.config_path.stat().st_mtime
        except FileNotFoundError:
            return {}

        if self._config_mtime == mtime:
            return self._config

        with self.config_path.open("r", encoding="utf-8") as fp:
            loaded = yaml.safe_load(fp) or {}
        self._config = loaded if isinstance(loaded, dict) else {}
        self._config_mtime = mtime
        return self._config

    def _enforcement_enabled(self, config: Dict[str, Any]) -> bool:
        if self.enforcement_override is not None:
            return self.enforcement_override.lower() in {"1", "true", "yes", "on"}
        return bool(config.get("enforcement_enabled", False))

    def _today(self, config: Dict[str, Any]) -> str:
        tz_name = str(config.get("timezone") or "Asia/Shanghai")
        if ZoneInfo is not None:
            try:
                return datetime.now(ZoneInfo(tz_name)).date().isoformat()
            except Exception:
                pass
        return datetime.now(timezone(timedelta(hours=8))).date().isoformat()

    def _model_group(self, config: Dict[str, Any], model: str) -> str:
        model_groups = config.get("model_groups") or {}
        if isinstance(model_groups, dict):
            group = model_groups.get(model)
            if isinstance(group, str) and group:
                return group
        return "foreign"

    def _daily_limit(
        self, config: Dict[str, Any], caller_id: str, model_group: str
    ) -> Optional[int]:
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

    def _used_tokens(self, day: str, caller_id: str, model_group: str) -> int:
        with sqlite3.connect(self.db_path, timeout=10) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(total_tokens), 0)
                FROM quota_usage_events
                WHERE day = ? AND caller_id = ? AND model_group = ? AND status = 'success'
                """,
                (day, caller_id, model_group),
            ).fetchone()
        return int(row[0] or 0)

    def _insert_event(
        self,
        day: str,
        model: str,
        model_group: str,
        caller: Dict[str, str],
        call_type: str,
        status: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        raw_usage: Dict[str, Any],
        error: Optional[str],
    ) -> None:
        with sqlite3.connect(self.db_path, timeout=10) as conn:
            conn.execute(
                """
                INSERT INTO quota_usage_events (
                    created_at, day, model, model_group, caller_id, user_id, team_id,
                    key_alias, api_key_hash, call_type, status, prompt_tokens,
                    completion_tokens, total_tokens, raw_usage, error
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now(timezone.utc).isoformat(),
                    day,
                    model,
                    model_group,
                    caller["caller_id"],
                    caller["user_id"],
                    caller["team_id"],
                    caller["key_alias"],
                    caller["api_key_hash"],
                    call_type,
                    status,
                    int(prompt_tokens or 0),
                    int(completion_tokens or 0),
                    int(total_tokens or 0),
                    json.dumps(raw_usage or {}, ensure_ascii=True),
                    error,
                ),
            )

    def _caller_identity(self, user_api_key_dict: Any) -> Dict[str, str]:
        user_id = self._get(user_api_key_dict, "user_id") or ""
        team_id = self._get(user_api_key_dict, "team_id") or ""
        key_alias = self._get(user_api_key_dict, "key_alias") or ""
        api_key_hash = self._get(user_api_key_dict, "api_key_hash") or ""

        metadata = self._get(user_api_key_dict, "metadata") or {}
        if isinstance(metadata, dict):
            user_id = user_id or str(metadata.get("employee_id") or metadata.get("user_id") or "")

        caller_id = user_id or team_id or key_alias or api_key_hash or "unknown"
        return {
            "caller_id": str(caller_id),
            "user_id": str(user_id),
            "team_id": str(team_id),
            "key_alias": str(key_alias),
            "api_key_hash": str(api_key_hash),
        }

    def _usage(self, response: Any) -> Dict[str, Any]:
        usage = self._get(response, "usage") or {}
        if hasattr(usage, "model_dump"):
            usage = usage.model_dump()
        elif not isinstance(usage, dict):
            usage = self._object_dict(usage)

        prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        completion_tokens = int(
            usage.get("completion_tokens") or usage.get("output_tokens") or 0
        )
        total_tokens = int(usage.get("total_tokens") or prompt_tokens + completion_tokens)
        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "raw_usage": usage,
        }

    def _get(self, obj: Any, key: str) -> Any:
        if obj is None:
            return None
        if isinstance(obj, dict):
            return obj.get(key)
        return getattr(obj, key, None)

    def _object_dict(self, obj: Any) -> Dict[str, Any]:
        if obj is None:
            return {}
        if hasattr(obj, "dict"):
            try:
                return obj.dict()
            except Exception:
                pass
        if hasattr(obj, "__dict__"):
            return dict(obj.__dict__)
        return {}


proxy_handler_instance = QuotaGuard()
