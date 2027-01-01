"""可选 LLM 接入：OpenAI-compatible 接口。

配置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL 后，规划与生成环节走真模型；
未配置或调用失败时返回 None，上层自动降级为规则规划器+模板生成。
"""
from __future__ import annotations

import json
import os
import urllib.request


def llm_configured() -> bool:
    return bool(os.getenv("LLM_API_KEY"))


def chat(system: str, user: str, timeout: float = 30.0) -> str | None:
    if not llm_configured():
        return None
    base = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    payload = json.dumps({
        "model": os.getenv("LLM_MODEL", "gpt-4o-mini"),
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.2,
    }).encode()
    req = urllib.request.Request(
        f"{base}/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {os.environ['LLM_API_KEY']}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read())
        return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None
