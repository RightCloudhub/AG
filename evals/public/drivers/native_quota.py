"""Standalone, conservative request admission for native benchmark providers."""

import json

FRAME_HEADROOM = 16


def token_bound(payload, kind):
    if kind == "chat":
        content = {
            key: payload[key] for key in ("messages", "tools", "response_format") if key in payload
        }
        prompt = len(json.dumps(content, ensure_ascii=False).encode())
        prompt += (len(payload["messages"]) + 1) * FRAME_HEADROOM
        return prompt, int(payload["max_tokens"])
    texts = payload["input"]
    return sum(len(t.encode()) for t in texts), 0


def charge_money(charge, prices):
    price = next((p for p in prices if p["model_id"] == charge["model_id"]), None)
    if price is None:
        return None
    if charge["kind"] == "chat":
        prompt, completion = charge.get("prompt_tokens"), charge.get("completion_tokens")
        if prompt is None or completion is None:
            return None
        return (
            prompt * price["prompt_per_million"] + completion * price["completion_per_million"]
        ) / 1_000_000
    rate = price.get("embedding_per_million")
    return (
        None
        if rate is None or charge.get("tokens") is None
        else charge["tokens"] * rate / 1_000_000
    )


def admit(calls, payload, *, kind, limits, prices):
    if any(c["tokens"] is None for c in calls):
        raise RuntimeError("unsettled or unknown usage; no new provider calls admitted")
    prompt, completion = token_bound(payload, kind)
    estimate = dict(
        model_id=payload["model"],
        kind=kind,
        prompt_tokens=prompt,
        completion_tokens=completion,
        tokens=prompt + completion,
    )
    token_limit = limits.get("tokens")
    if (
        token_limit is not None
        and sum(c["tokens"] for c in calls) + estimate["tokens"] > token_limit
    ):
        raise RuntimeError("native provider token ceiling cannot cover this request")
    money_limit = limits.get("money")
    if money_limit is not None:
        amounts = [charge_money(c, prices) for c in [*calls, estimate]]
        if any(v is None for v in amounts) or sum(amounts) > money_limit:
            raise RuntimeError("native provider money ceiling cannot cover this request")
