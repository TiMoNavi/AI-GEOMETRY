"""Chat-completions control for the same anonymous Q09 region-choice task."""

import json

from . import gateway


class ChatControlError(ValueError):
    """Retain request metadata when a provider fails to return a usable choice."""

    def __init__(self, reason, receipt):
        super().__init__(reason)
        self.receipt = receipt


def choose_region(model, state, questions, *, ranked_pair=False):
    question = questions["next_region"]
    candidates = question["criteria"]
    if set(questions) != {"next_region"} or question["type"] != "choice" or not candidates:
        raise ValueError("expected one region Choice question with candidates")

    inputs = json.dumps({"state": state, "questions": questions}, ensure_ascii=False, allow_nan=False)
    output_format = "Return exactly one candidate ID from the supplied criteria."
    if ranked_pair:
        output_format = ("Return only a JSON array of two distinct candidate IDs, ranked by "
                         "their likelihood of being the best first choice, most likely first.")
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": output_format},
            {"role": "user", "content": inputs},
        ],
    }
    data, transport = gateway.call("fox", "/v1/chat/completions", payload)
    receipt = dict(transport)
    receipt.update(
        requested_model=model,
        returned_model=data.get("model"),
        usage={key: value for key, value in (data.get("usage") or {}).items()
               if key in ("prompt_tokens", "completion_tokens", "total_tokens") and type(value) is int}
        if isinstance(data.get("usage"), dict) else None,
    )
    if receipt.get("http") != 200:
        raise ChatControlError(f"chat control request failed: {receipt}", receipt)
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ChatControlError("expected a single chat completion", receipt)
    message = choices[0].get("message")
    if choices[0].get("finish_reason") != "stop" or not isinstance(message, dict):
        raise ChatControlError("chat completion did not finish with a response", receipt)
    content = message.get("content")
    if ranked_pair and isinstance(content, str):
        try:
            ids = json.loads(content)
        except ValueError as exc:
            raise ChatControlError("expected a JSON pair of candidate IDs", receipt) from exc
        if (not isinstance(ids, list) or len(ids) != 2 or ids[0] == ids[1]
                or not all(isinstance(rid, str) and rid in candidates for rid in ids)):
            raise ChatControlError("expected two distinct IDs from the current candidate list", receipt)
        return ids, receipt
    if not isinstance(content, str) or content.strip() not in candidates:
        raise ChatControlError("chat completion did not select one supplied candidate ID", receipt)
    return content.strip(), receipt
