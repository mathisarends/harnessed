import json
from pathlib import Path

import pytest

from harnessed.errors import SessionFormatError
from harnessed.events import Approval, Inbox, Model, Subagent, Tool, Turn
from harnessed.events.codec import builtin_codec
from harnessed.events.registry import EventRegistry
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.models import (
    Decision,
    InputOrigin,
    ModelInfo,
    ModelRequest,
    ModelUsage,
    ToolCall,
    ToolRequirement,
    UserMessage,
)


def test_canonical_tags_roundtrip_with_discriminated_schema():
    assert set(EventRegistry().schema()["discriminator"]["mapping"]) == set(SESSION_EVENT_TYPES)
    event = Turn.StartedEvent("one")
    assert builtin_codec().encode(event) == {
        "version": 12,
        "type": "turn.started",
        "data": {
            "turn_id": "one",
            "input_id": None,
            "settings": {"max_tokens": None, "temperature": None, "provider_options": {}},
            "output_schema": None,
            "limits": {"max_steps": None, "token_budget": None},
            "final_step": "none",
            "prior_tokens": 0,
        },
    }
    assert builtin_codec().decode(builtin_codec().encode(event)) == event


@pytest.mark.parametrize("version", [8, 13])
def test_unsupported_audit_versions_are_rejected(version):
    record = builtin_codec().encode(Turn.StartedEvent("one"))
    record["version"] = version
    with pytest.raises(SessionFormatError, match="Unsupported session record version"):
        builtin_codec().decode(record)


def test_v9_audit_record_from_0341_decodes_and_reencodes_in_current_format():
    fixture = Path(__file__).with_name("fixtures") / "audit-v9-usage.json"
    old = json.loads(fixture.read_bytes())
    codec = builtin_codec()
    event = codec.decode(old)
    assert isinstance(event, Model.UsageRecordedEvent)
    assert event.model is None
    assert event.usage == ModelUsage(13, 2, cache_write_tokens=5, cost=0.5)
    latest = codec.encode(event)
    assert latest["version"] == 12
    assert codec.decode(latest) == event


def test_v10_audit_records_from_0350_decode_with_tool_policy_defaults():
    fixture = Path(__file__).with_name("fixtures") / "audit-v10-tool-policy.jsonl"
    records = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()]
    codec = builtin_codec()
    request, policy = (codec.decode(record) for record in records)

    assert isinstance(request, Model.RequestedEvent)
    assert request.request.tool_requirement == ToolRequirement.auto()
    assert isinstance(policy, Tool.PolicyAppliedEvent)
    assert (policy.decision, policy.reason) == (Decision.DENY, None)


def test_v11_audit_from_0360_preserves_delegation_without_inventing_authorization():
    fixture = Path(__file__).with_name("fixtures") / "audit-v11-delegation.jsonl"
    records = [json.loads(line) for line in fixture.read_text(encoding="utf-8").splitlines()]
    codec = builtin_codec()
    events = [codec.decode(record) for record in records]
    inbox, approval, started, finished = events

    assert isinstance(inbox, Inbox.AddedEvent)
    assert inbox.message.origin is InputOrigin.APPLICATION
    assert inbox.user_instruction is None
    assert isinstance(approval, Approval.RequestedEvent)
    assert approval.execution is None and approval.review is None and not approval.human
    assert isinstance(started, Subagent.StartedEvent)
    assert started.call_id == approval.call.id == "original-call"
    assert not started.fork and not started.followup
    assert isinstance(finished, Subagent.FinishedEvent)
    assert finished.child_session_id == started.child_session_id == "child"
    assert finished.run_id is None

    rewritten = [codec.encode(event) for event in events]
    assert {record["version"] for record in rewritten} == {12}
    assert [codec.decode(record) for record in rewritten] == events


def test_model_request_fixture_uses_the_canonical_codec():
    path = Path(__file__).with_name("fixtures") / "model_requests.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    events = [builtin_codec().decode(record) for record in records]
    assert len(events) == 7
    assert isinstance(events[2], Model.RequestedEvent)
    assert events[2].request_id == "request"
    assert events[2].request.messages[0].text == "hello"
    assert [builtin_codec().encode(event)["type"] for event in events] == [
        r["type"] for r in records
    ]


@pytest.mark.parametrize(
    "record",
    [
        {"type": "turn.started", "data": {"turn_id": "one"}},
        {"version": True, "type": "turn.started", "data": {"turn_id": "one"}},
        {"version": 1, "type": "turn.started", "data": {"turn_id": "one"}},
        {"version": 2, "type": "turn.started", "data": {"turn_id": "one"}},
        {"version": 10, "type": "turn/start", "data": {"turn_id": "one"}},
        {"version": 10, "type": "TurnStartedEvent", "data": {"turn_id": "one"}},
        {"version": 10, "type": "turn.started", "data": {"turn_id": "one", "extra": 1}},
        {"version": 10, "type": "turn.started", "data": {"turn_id": ""}},
        {"version": 10, "type": "step.started", "data": {"turn_id": "one", "step": True}},
        {"version": 10, "type": "step.started", "data": {"turn_id": "one", "step": 0}},
        {"version": 10, "type": "turn.ended", "data": {"turn_id": "one", "reason": "typo"}},
        {"version": 10, "type": "turn.started", "seq": False, "data": {"turn_id": "one"}},
        {"version": 10, "type": "turn.started", "data": {"turn_id": "one", "type": "turn.ended"}},
    ],
)
def test_invalid_records_fail_at_the_codec_boundary(record):
    with pytest.raises(SessionFormatError):
        builtin_codec().decode(record)


def test_nested_values_reject_non_json_keys_and_obsolete_fields():
    record = builtin_codec().encode(Tool.CallRequestedEvent(ToolCall("read")))
    record["data"]["call"]["arguments"] = {1: "not a JSON key"}
    with pytest.raises(SessionFormatError):
        builtin_codec().decode(record)
    record = builtin_codec().encode(
        Model.RequestedEvent(
            ModelRequest((UserMessage("hello"),)), request_id="request", model=ModelInfo("test")
        )
    )
    record["data"]["request"]["cache_breakpoints"] = [1]
    with pytest.raises(SessionFormatError):
        builtin_codec().decode(record)


@pytest.mark.parametrize("role", ["user", "system", "tool"])
def test_messages_reject_fields_from_other_variants(role):
    payload = {"role": role, "content": "text", "tool_calls": [{"name": "unsafe"}]}
    if role == "tool":
        payload["tool_call_id"] = "call"
    record = {
        "version": 10,
        "type": "model.requested",
        "data": {"request": {"model": "test", "messages": [payload]}},
    }
    with pytest.raises(SessionFormatError):
        builtin_codec().decode(record)
