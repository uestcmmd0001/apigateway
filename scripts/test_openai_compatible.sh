#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:4000/v1}"
API_KEY="${API_KEY:-${LITELLM_MASTER_KEY:-}}"
MODEL="${MODEL:-company-fast}"

if [[ -z "${API_KEY}" ]]; then
  echo "Missing API_KEY. Set API_KEY to a LiteLLM virtual key or LITELLM_MASTER_KEY."
  exit 1
fi

response="$(curl -sS "${BASE_URL}/chat/completions" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d "{
    \"model\": \"${MODEL}\",
    \"messages\": [
      {\"role\": \"system\", \"content\": \"You are a concise assistant.\"},
      {\"role\": \"user\", \"content\": \"Reply with: gateway ok\"}
    ],
    \"temperature\": 0
  }")"

if command -v jq >/dev/null 2>&1; then
  echo "${response}" | jq .
else
  echo "${response}"
fi
