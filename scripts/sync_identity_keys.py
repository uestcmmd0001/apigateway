#!/usr/bin/env python3
import argparse
import csv
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path


DEFAULT_INPUT = Path("data/identity_mappings.csv")
DEFAULT_OUTPUT = Path("data/issued_virtual_keys.csv")


def api_request(base_url, master_key, path, payload):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=data,
        headers={
            "Authorization": f"Bearer {master_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{path} failed with HTTP {exc.code}: {body}") from exc


def load_issued(path):
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    return {row["identity_key"]: row for row in rows}


def write_issued(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "identity_key",
        "identity_type",
        "identity_id",
        "display_name",
        "team_id",
        "environment",
        "key_alias",
        "virtual_key",
        "models",
        "max_budget",
        "budget_duration",
        "rpm_limit",
        "tpm_limit",
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def split_models(value):
    return [item.strip() for item in value.split(";") if item.strip()]


def optional_number(value, cast):
    value = str(value or "").strip()
    if not value:
        return None
    return cast(value)


def build_payload(row):
    identity_type = row["identity_type"].strip()
    identity_id = row["identity_id"].strip()
    environment = row["environment"].strip()
    display_name = row["display_name"].strip()
    team_id = row["team_id"].strip()
    key_alias = f"{identity_type}-{identity_id}-{environment}"
    models = split_models(row["models"])

    payload = {
        "key_alias": key_alias,
        "user_id": identity_id,
        "team_id": team_id,
        "models": models,
        "metadata": {
            "identity_type": identity_type,
            "identity_id": identity_id,
            "display_name": display_name,
            "environment": environment,
            "mapping_strategy": "fixed_identity_to_virtual_key",
        },
    }

    max_budget = optional_number(row.get("max_budget"), float)
    rpm_limit = optional_number(row.get("rpm_limit"), int)
    tpm_limit = optional_number(row.get("tpm_limit"), int)
    budget_duration = str(row.get("budget_duration") or "").strip()

    if max_budget is not None:
        payload["max_budget"] = max_budget
    if budget_duration:
        payload["budget_duration"] = budget_duration
    if rpm_limit is not None:
        payload["rpm_limit"] = rpm_limit
    if tpm_limit is not None:
        payload["tpm_limit"] = tpm_limit

    return key_alias, payload


def main():
    parser = argparse.ArgumentParser(
        description="Create fixed identity -> LiteLLM virtual key mappings."
    )
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--base-url", default=os.getenv("LITELLM_BASE_URL", "http://localhost:4000"))
    parser.add_argument("--master-key", default=os.getenv("LITELLM_MASTER_KEY", ""))
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="Create a new virtual key even if the identity already has one in the local issued file.",
    )
    args = parser.parse_args()

    if not args.master_key:
        print("Missing LITELLM_MASTER_KEY or --master-key.", file=sys.stderr)
        return 1

    input_path = Path(args.input)
    output_path = Path(args.output)
    issued = load_issued(output_path)
    output_rows = list(issued.values())

    with input_path.open("r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))

    by_identity_key = {row["identity_key"]: row for row in output_rows}
    for row in rows:
        identity_key = f"{row['identity_type'].strip()}:{row['identity_id'].strip()}:{row['environment'].strip()}"
        if identity_key in by_identity_key and not args.rotate:
            print(f"SKIP {identity_key}: existing virtual key kept")
            continue

        key_alias, payload = build_payload(row)
        response = api_request(args.base_url, args.master_key, "/key/generate", payload)
        virtual_key = response.get("key")
        if not virtual_key:
            raise RuntimeError(f"/key/generate did not return key for {identity_key}: {response}")

        issued_row = {
            "identity_key": identity_key,
            "identity_type": row["identity_type"].strip(),
            "identity_id": row["identity_id"].strip(),
            "display_name": row["display_name"].strip(),
            "team_id": row["team_id"].strip(),
            "environment": row["environment"].strip(),
            "key_alias": key_alias,
            "virtual_key": virtual_key,
            "models": row["models"].strip(),
            "max_budget": row.get("max_budget", "").strip(),
            "budget_duration": row.get("budget_duration", "").strip(),
            "rpm_limit": row.get("rpm_limit", "").strip(),
            "tpm_limit": row.get("tpm_limit", "").strip(),
        }
        by_identity_key[identity_key] = issued_row
        print(f"CREATED {identity_key}: {key_alias}")

    write_issued(output_path, list(by_identity_key.values()))
    print(f"Wrote issued key registry: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
