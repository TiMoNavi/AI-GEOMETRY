import io
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import URLError

import pytest

from angrid.agent import jev_choice


CANDIDATES = {"A": {"state": "mixed"}, "B": {"state": "solid"}, "C": {"state": "boundary"}}
CHOICE = {"type": "choice", "choice": "C", "confidence": 0.2, "probabilities": {"A": 0.4, "B": 0.4, "C": 0.2}}


def reply(answer, *, model=jev_choice.MODEL, question="region"):
    data = {"model": model, "choices": [{"message": {"content": json.dumps({question: answer})}}],
            "usage": {"total_tokens": 89, "provider_detail": "private"}}
    response = io.BytesIO(json.dumps(data).encode())
    response.status = 200
    return response


def test_jev_uses_choice_first_then_stable_score_order(monkeypatch):
    monkeypatch.setenv("FOXAPI_KEY", "test-only")
    opener = Mock()
    opener.open.return_value = reply(CHOICE)
    with (patch.object(jev_choice, "build_opener", return_value=opener),
          patch.object(jev_choice, "_windows_api_key") as vault):
        receipt = jev_choice.rank_candidates("Find a seat", CANDIDATES, observation="Local metres",
                                             limit=2, timeout_s=1.5)
    vault.assert_not_called()
    request, = opener.open.call_args.args
    assert opener.open.call_args.kwargs == {"timeout": 1.5}
    assert request.full_url == jev_choice.ENDPOINT
    assert request.get_header("Authorization") == "Bearer test-only"
    payload = json.loads(request.data)
    assert payload["model"] == jev_choice.MODEL
    content = json.loads(payload["messages"][0]["content"])
    assert content["state"] == {"observation": "Local metres", "candidates": CANDIDATES}
    assert set(content["questions"]["region"]["criteria"]) == set(CANDIDATES)
    assert "at most 2 regions" in content["questions"]["region"]["instructions"]
    assert receipt["selected"] == ["C", "A"]
    assert receipt["model"] == jev_choice.MODEL and receipt["usage"] == {"total_tokens": 89}
    assert receipt["elapsed_ms"] >= 0


def test_unconfigured_jev_does_not_open_connection(monkeypatch):
    monkeypatch.delenv("FOXAPI_KEY", raising=False)
    monkeypatch.setattr(jev_choice, "_windows_api_key", lambda: "")
    with patch.object(jev_choice, "build_opener") as opener, pytest.raises(jev_choice.JevUnavailable) as caught:
        jev_choice.rank_candidates("Find a seat", CANDIDATES, limit=2)
    assert caught.value.reason == "not_configured"
    opener.assert_not_called()


def test_action_choice_uses_observation_instructions_and_decodes_action_field(monkeypatch):
    monkeypatch.setenv("FOXAPI_KEY", "test-only")
    with patch.object(jev_choice, "build_opener") as opener:
        opener.return_value.open.return_value = reply(CHOICE, question="action")
        answer = jev_choice.rank_candidates("Choose an observation", CANDIDATES, limit=1, question="action")
        request, = opener.return_value.open.call_args.args
    questions = json.loads(json.loads(request.data)["messages"][0]["content"])["questions"]
    assert set(questions) == {"action"} and "read-only observation" in questions["action"]["instructions"]
    assert answer["selected"] == ["C"]


def test_windows_key_is_read_from_checkout_specific_target(monkeypatch, tmp_path):
    backend = Mock()
    backend.CRED_TYPE_GENERIC = 1
    backend.CredRead.return_value = {"CredentialBlob": "vault-test-only".encode("utf-16-le")}
    monkeypatch.setitem(sys.modules, "win32cred", backend)
    monkeypatch.setitem(sys.modules, "pywintypes", SimpleNamespace(error=OSError))
    monkeypatch.setattr(jev_choice, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("FOXAPI_KEY", raising=False)
    with patch.object(jev_choice, "build_opener") as opener:
        opener.return_value.open.return_value = reply(CHOICE)
        jev_choice.rank_candidates("Find a seat", CANDIDATES, limit=2)
        request, = opener.return_value.open.call_args.args
    target = jev_choice.credential_target()
    assert request.get_header("Authorization") == "Bearer vault-test-only"
    backend.CredRead.assert_called_once_with(target, backend.CRED_TYPE_GENERIC, 0)
    monkeypatch.setattr(jev_choice, "PROJECT_ROOT", tmp_path / "second-checkout")
    assert target != jev_choice.credential_target()
    for malformed in (b"x", b"\x00\xd8", "test\x00".encode("utf-16-le")):
        backend.CredRead.return_value = {"CredentialBlob": malformed}
        with pytest.raises(jev_choice.JevUnavailable, match="invalid_configuration"):
            jev_choice._windows_api_key()
    backend.CredRead.side_effect = OSError("credential unavailable")
    assert jev_choice._windows_api_key() == ""
    monkeypatch.setitem(sys.modules, "win32cred", None)
    assert jev_choice._windows_api_key() == ""


@pytest.mark.parametrize(("answer", "model", "reason"), [
    (dict(CHOICE, choice="foreign"), jev_choice.MODEL, "invalid_response"),
    (dict(CHOICE, probabilities={"A": 0.5, "B": 0.5}), jev_choice.MODEL, "invalid_response"),
    (dict(CHOICE, probabilities={"A": True, "B": 0.3, "C": 0.7}), jev_choice.MODEL, "invalid_response"),
    (dict(CHOICE, confidence=float("nan")), jev_choice.MODEL, "invalid_response"),
    (CHOICE, "other-model", "unexpected_model"),
])
def test_invalid_choice_is_rejected(monkeypatch, answer, model, reason):
    monkeypatch.setenv("FOXAPI_KEY", "test-only")
    with patch.object(jev_choice, "build_opener") as opener, pytest.raises(jev_choice.JevUnavailable) as caught:
        opener.return_value.open.return_value = reply(answer, model=model)
        jev_choice.rank_candidates("Find a seat", CANDIDATES, limit=2)
    assert caught.value.reason == reason


def test_relay_timeout_is_reportable_and_never_retried(monkeypatch):
    monkeypatch.setenv("FOXAPI_KEY", "test-only")
    with patch.object(jev_choice, "build_opener") as opener, pytest.raises(jev_choice.JevUnavailable) as caught:
        opener.return_value.open.side_effect = URLError(TimeoutError())
        jev_choice.rank_candidates("Find a seat", CANDIDATES, limit=2)
    assert caught.value.reason == "timeout"
    assert opener.return_value.open.call_count == 1
