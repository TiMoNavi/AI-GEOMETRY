"""Independent socket-wall and socket-floor questions for one observed octree frontier."""

import json
import math

from experiments.jev_gateway import gateway


FEATURES = {
    "wall": "an inner wall descending from the surrounding upper deck into a recessed socket",
    "floor": "a socket floor lying below the surrounding upper deck inside a recess",
}


def questions_for(state):
    questions = {}
    for index, row in enumerate(state["candidates"]):
        region_id = row["id"]
        for feature, description in FEATURES.items():
            question_id = f"{region_id}_{feature}"
            if question_id in questions:
                raise ValueError(f"Duplicate candidate ID {region_id}")
            questions[question_id] = {
                "type": "noul",
                "instructions": f"In `candidates[{index}]` (region {region_id}), do the observed "
                                f"surface heights and XY maps indicate any part of {description}? "
                                "Judge this region individually, including partial features.",
            }
    return questions


def validate_answers(questions, answers):
    if not isinstance(answers, dict) or set(answers) != set(questions):
        raise ValueError("Noul answer IDs differ from the submitted question IDs")
    for key, answer in answers.items():
        if questions[key]["type"] != "noul" or not isinstance(answer, dict) or answer.get("type") != "noul":
            raise ValueError(f"Expected a Noul answer for {key}")
        value = answer.get("noul")
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
            raise ValueError(f"Invalid Noul probability for {key}")
    return answers


def query(state, questions):
    if not questions:
        raise ValueError("An empty frontier has no questions to send")
    content = json.dumps({"state": state, "questions": questions}, separators=(",", ":"), allow_nan=False)
    data, receipt = gateway.call("fox", gateway.CHAT_PATH, {
        "model": gateway.MODEL, "messages": [{"role": "user", "content": content}],
    })
    receipt.update(returned_model=data.get("model"), usage=data.get("usage"))
    if receipt.get("http") != 200 or data.get("model") != gateway.MODEL:
        raise ValueError(f"Jev Noul request failed: {receipt}")
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("Expected one complete Jev chat response")
    choice = choices[0]
    message = choice.get("message")
    if choice.get("finish_reason") != "stop" or not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("Expected a finished Jev message containing the typed answers")
    answers = json.loads(message["content"])
    return validate_answers(questions, answers), receipt
