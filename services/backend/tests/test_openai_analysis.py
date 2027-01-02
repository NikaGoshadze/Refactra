import json
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from refactra.analysis_context import prepare_analysis_context, save_analysis_context
from refactra.analysis_request import AnalysisModelInput, BudgetExceeded
from refactra.models import ModelReservation
from refactra.openai_analysis import (
    PRICING,
    AnalysisProviderError,
    ModelPricing,
    OpenAIAnalysisProvider,
    execute_read_only_analysis,
    pricing_from_env,
)
from refactra.repository_analysis_worker import (
    WORKFLOW,
    enqueue_repository_analysis,
    process_repository_analysis,
)
from refactra.repository_snapshot import SourceFile
from refactra.worker import claim_command

from .test_analysis_context import prepare as prepare_run
from .test_model_reservations import prepare


def test_expanded_output_is_reserved_and_sent(session_factory):
    run_id, attempt = prepare(session_factory).run_id, uuid4()

    def handle(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        with session_factory() as session:
            row = session.get(ModelReservation, attempt)
            assert row.output_tokens == json.loads(request.content)["max_output_tokens"] == 6000
            assert row.maximum_cost_usd == Decimal("0.027075")
        return httpx.Response(200, json=response())

    provider = OpenAIAnalysisProvider("fixture", httpx.MockTransport(handle))
    execute_read_only_analysis(session_factory, run_id, attempt, provider, max_output_tokens=6000)


def response():
    return {
        "object": "response",
        "id": "resp_fixture",
        "model": PRICING.model,
        "service_tier": "default",
        "status": "completed",
        "error": None,
        "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "src/cart.py:1 needs review"}],
            }
        ],
    }


@pytest.mark.parametrize("cached,expected", [(20, 20), (True, None), (101, None)])
def test_cached_usage_is_validated_provider_metadata(cached, expected):
    payload = response()
    payload["usage"]["input_tokens_details"] = {"cached_tokens": cached}
    provider = OpenAIAnalysisProvider(
        "private-key", httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    result = provider._generate(AnalysisModelInput(PRICING.model, "instructions", "{}", 3000))
    assert result.cached_input_tokens == expected


@pytest.mark.parametrize("response_id", [None, 123, "", " \n"])
def test_missing_or_blank_response_ids_are_rejected_with_confirmed_usage(response_id):
    payload = response()
    payload["id"] = response_id
    provider = OpenAIAnalysisProvider(
        "private-key", httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    with pytest.raises(AnalysisProviderError) as error:
        provider._generate(AnalysisModelInput(PRICING.model, "instructions", "{}", 3000))
    assert error.value.usage == (100, 20)


@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "incomplete",
        "refusal",
        "timeout",
        "unknown",
        "model",
        "tier",
        "bad_usage",
        "tool",
    ],
)
def test_committed_admission_settlement_and_no_replay(session_factory, outcome):
    run_id, attempt = prepare(session_factory).run_id, uuid4()
    calls, counted = [], {}

    def handle(request):
        body = json.loads(request.content)
        assert request.headers["authorization"] == "Bearer private-key"
        assert request.url.host == "api.openai.com"
        if request.url.path.endswith("/input_tokens"):
            counted.update(body)
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        calls.append(request)
        # Independent transaction sees the hold before any paid transport takes place.
        with session_factory() as session:
            row = session.get(ModelReservation, attempt)
            assert row is not None and row.settled_at is None
        assert all(body[key] == value for key, value in counted.items())
        assert body["reasoning"] == {"effort": "none"} and body["model"] == PRICING.model
        assert body["max_output_tokens"] == 3000 and body["store"] is False
        assert body["service_tier"] == "default" and body["truncation"] == "disabled"
        assert body["tools"] == []
        data = response()
        if outcome == "timeout":
            raise httpx.ReadTimeout("private source", request=request)
        if outcome == "incomplete":
            data["status"] = "incomplete"
        if outcome == "refusal":
            data["output"][0]["content"] = [{"type": "refusal", "refusal": "private source"}]
        if outcome == "unknown":
            data["usage"] = None
        if outcome == "model":
            data["model"] = "unexpected-model"
        if outcome == "tier":
            data["service_tier"] = "priority"
        if outcome == "bad_usage":
            data["usage"]["total_tokens"] = 1
        if outcome == "tool":
            data["output"] = [{"type": "function_call", "name": "run_command"}]
        return httpx.Response(200, json=data)

    provider = OpenAIAnalysisProvider("private-key", httpx.MockTransport(handle))
    if outcome == "success":
        result = execute_read_only_analysis(session_factory, run_id, attempt, provider)
        assert result.response_id == "resp_fixture" and result.usage == (100, 20)
        assert "src/cart.py:1" in result.text and "src/cart.py" not in repr(result)
    else:
        with pytest.raises(AnalysisProviderError) as error:
            execute_read_only_analysis(session_factory, run_id, attempt, provider)
        assert "private" not in str(error.value)
    assert "private-key" not in repr(provider)
    with session_factory() as session:
        row = session.get(ModelReservation, attempt)
        assert row.maximum_cost_usd == Decimal("0.013575")
        if outcome in {"success", "incomplete", "refusal", "tool"}:
            assert row.actual_cost_usd == Decimal("0.000165") and row.settled_at is not None
        else:
            assert row.actual_cost_usd is None and row.settled_at is None
    with pytest.raises(ValueError, match="resending is forbidden"):
        execute_read_only_analysis(session_factory, run_id, attempt, provider)
    assert len(calls) == 1


@pytest.mark.parametrize("tokens", [True, 0, "100", 12001])
def test_invalid_or_excessive_count_never_allocates_or_generates(session_factory, tokens):
    run_id, attempt = prepare(session_factory).run_id, uuid4()

    def handle(request):
        assert request.url.path.endswith("/input_tokens")
        return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": tokens})

    with pytest.raises((AnalysisProviderError, BudgetExceeded)):
        execute_read_only_analysis(
            session_factory,
            run_id,
            attempt,
            OpenAIAnalysisProvider("private-key", httpx.MockTransport(handle)),
        )
    with session_factory() as session:
        assert session.get(ModelReservation, attempt) is None


@pytest.mark.parametrize("planning", [False, True])
def test_over_budget_read_only_request_recounts_a_pinned_excerpt(session_factory, planning):
    run, snapshot, _ = prepare_run(session_factory)
    snapshot = replace(snapshot, files=(SourceFile("src/cart.py", b"# cart source\n" * 800),))
    with session_factory.begin() as session:
        save_analysis_context(session, prepare_analysis_context(run, snapshot))
        enqueue_repository_analysis(session, run.id)
    requests = []

    def handle(request):
        body = json.loads(request.content)
        payload = json.loads(body["input"])
        excerpt = payload["content"]["files"][0].get("excerpt", False)
        assert payload["task_text"] == "Refactor cart" and payload["base_sha"] == run.base_sha
        requests.append((request.url.path, excerpt))
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200,
                json={"object": "response.input_tokens", "input_tokens": 100 if excerpt else 12001},
            )
        assert len(payload["content"]["files"][0]["text"]) <= 2400
        return httpx.Response(200, json=response())

    provider = OpenAIAnalysisProvider("fixture", httpx.MockTransport(handle))
    command = claim_command(session_factory, "fixture", workflow=WORKFLOW)
    assert process_repository_analysis(
        session_factory, command, "fixture", provider, authorize=lambda _run: None
    )
    attempt = uuid4() if planning else command
    if planning:
        requests.clear()
        execute_read_only_analysis(session_factory, run.id, attempt, provider, planning=True)
    assert requests == [
        ("/v1/responses/input_tokens", False),
        ("/v1/responses/input_tokens", True),
        ("/v1/responses", True),
    ]
    with session_factory() as session:
        assert session.get(ModelReservation, attempt).settled_at is not None


@pytest.mark.parametrize("planning", [False, True])
def test_a_repository_with_hundreds_of_files_still_fits(session_factory, planning):
    """Its function index and file list alone are longer than one request may be."""
    run, snapshot, _ = prepare_run(session_factory)
    functions = b"".join(
        b"def total_for_group_%d(items):\n    return sum(item.price for item in items)\n\n\n" % n
        for n in range(190)
    )
    files = [SourceFile(f"src/shop/orders/part_{n:03}/module.py", functions) for n in range(900)]
    files.append(SourceFile("src/cart.py", functions))
    snapshot = replace(snapshot, files=tuple(files))
    with session_factory.begin() as session:
        save_analysis_context(session, prepare_analysis_context(run, snapshot))
        enqueue_repository_analysis(session, run.id)
    sent = []

    def handle(request):
        body = json.loads(request.content)
        if request.url.path.endswith("/input_tokens"):
            tokens = len(body["input"]) // 3
            answer = {"object": "response.input_tokens", "input_tokens": tokens}
            return httpx.Response(200, json=answer)
        sent.append(json.loads(body["input"]))
        return httpx.Response(200, json=response())

    provider = OpenAIAnalysisProvider("fixture", httpx.MockTransport(handle))
    command = claim_command(session_factory, "fixture", workflow=WORKFLOW)
    assert process_repository_analysis(
        session_factory, command, "fixture", provider, authorize=lambda _run: None
    )
    if planning:
        execute_read_only_analysis(session_factory, run.id, uuid4(), provider, planning=True)
    payload = sent[-1]
    assert payload["content"]["files"][0]["path"] == "src/cart.py"
    assert "src/cart.py" in payload["inventory"]["file_paths"]
    assert "more files exist that are not listed" in payload["inventory"]["unlisted"]


@pytest.mark.parametrize(
    "status,content",
    [
        (401, b"private-key"),
        (429, b"private source"),
        (302, b""),
        (200, b"invalid JSON"),
        (200, b"x" * (1024 * 1024 + 1)),
    ],
)
def test_transport_failures_are_sanitized_and_never_retried(status, content):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, content=content, headers={"location": "https://example.com"})

    provider = OpenAIAnalysisProvider("private-key", httpx.MockTransport(handle))
    with pytest.raises(AnalysisProviderError) as error:
        provider.count_input_tokens(AnalysisModelInput(PRICING.model, "private source", "{}", 3000))
    assert "private" not in str(error.value) and len(calls) == 1


BUSY = [
    (503, {"error": {"type": "service_unavailable_error", "code": "server_is_overloaded"}}),
    (429, {"error": {"type": "requests", "code": "rate_limit_exceeded"}}),
    (429, {"error": {"type": "requests", "code": "slow_down"}}),
]


@pytest.mark.parametrize("busy", [1, 3, 4])
def test_a_busy_provider_is_asked_again_within_one_reservation(session_factory, monkeypatch, busy):
    run, _, context = prepare_run(session_factory)
    with session_factory.begin() as session:
        save_analysis_context(session, context)
    waits, answers = [], [httpx.Response(status, json=body) for status, body in [*BUSY, BUSY[0]]]
    answers[0].headers["retry-after"] = "5"
    answers = [*answers[:busy], httpx.Response(200, json=response())]
    monkeypatch.setattr("refactra.openai_analysis.sleep", waits.append)

    def handle(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        return answers.pop(0)

    provider = OpenAIAnalysisProvider("fixture", httpx.MockTransport(handle))
    attempt = uuid4()
    if busy == 4:
        with pytest.raises(AnalysisProviderError) as error:
            execute_read_only_analysis(session_factory, run.id, attempt, provider)
        assert error.value.http_status == 503
    else:
        execute_read_only_analysis(session_factory, run.id, attempt, provider)
    assert waits == [5, 8, 20][: min(busy, 3)]
    with session_factory() as session:
        (reservation,) = session.scalars(select(ModelReservation)).all()
        assert (reservation.settled_at is not None) is (busy < 4)


@pytest.mark.parametrize(
    "status,code", [(429, "insufficient_quota"), (429, "credit_balance_exhausted"), (500, None)]
)
def test_an_answer_that_may_be_final_or_paid_is_not_asked_again(monkeypatch, status, code):
    monkeypatch.setattr("refactra.openai_analysis.sleep", lambda _: pytest.fail("waited"))
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, json={"error": {"code": code}})

    provider = OpenAIAnalysisProvider("key", httpx.MockTransport(handle))
    with pytest.raises(AnalysisProviderError) as error:
        provider._generate(AnalysisModelInput(PRICING.model, "instructions", "{}", 3000))
    assert (error.value.http_status, error.value.provider_code) == (status, code)
    assert len(calls) == 1


MODEL_SETTINGS = (
    "REFACTRA_OPENAI_MODEL",
    "REFACTRA_OPENAI_INPUT_USD_PER_MILLION",
    "REFACTRA_OPENAI_OUTPUT_USD_PER_MILLION",
    "REFACTRA_OPENAI_CONTEXT_TOKENS",
)


@pytest.fixture
def model_env(monkeypatch):
    for name in MODEL_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_the_default_model_and_prices_apply_without_settings(model_env):
    assert pricing_from_env() == PRICING
    assert OpenAIAnalysisProvider("key").pricing == PRICING


def test_another_model_comes_with_its_own_prices(model_env):
    model_env.setenv("REFACTRA_OPENAI_MODEL", "gpt-6-mini-2027-01-10")
    model_env.setenv("REFACTRA_OPENAI_INPUT_USD_PER_MILLION", "0.50")
    model_env.setenv("REFACTRA_OPENAI_OUTPUT_USD_PER_MILLION", "3")
    model_env.setenv("REFACTRA_OPENAI_CONTEXT_TOKENS", "200000")
    expected = ModelPricing("gpt-6-mini-2027-01-10", 200_000, Decimal("0.50"), Decimal("3"))
    assert pricing_from_env() == expected
    # Requests are built for, and checked against, the configured model.
    provider = OpenAIAnalysisProvider("key")
    assert provider.pricing == expected
    assert provider._input(AnalysisModelInput(expected.model, "x", "{}", 100))["model"] == (
        expected.model
    )
    with pytest.raises(ValueError, match="Unsupported"):
        provider._input(AnalysisModelInput(PRICING.model, "x", "{}", 100))


def test_the_default_model_can_be_repriced_alone(model_env):
    model_env.setenv("REFACTRA_OPENAI_OUTPUT_USD_PER_MILLION", "5.00")
    assert pricing_from_env() == replace(PRICING, output_usd_per_million=Decimal("5.00"))


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"REFACTRA_OPENAI_MODEL": "gpt-6-mini"}, "needs"),
        (
            {"REFACTRA_OPENAI_MODEL": "gpt-6-mini", "REFACTRA_OPENAI_INPUT_USD_PER_MILLION": "1"},
            "needs",
        ),
        ({"REFACTRA_OPENAI_MODEL": "gpt 6; rm -rf"}, "model name"),
        ({"REFACTRA_OPENAI_INPUT_USD_PER_MILLION": "cheap"}, "numbers"),
        ({"REFACTRA_OPENAI_INPUT_USD_PER_MILLION": "0"}, "positive"),
        ({"REFACTRA_OPENAI_OUTPUT_USD_PER_MILLION": "-1"}, "positive"),
        ({"REFACTRA_OPENAI_OUTPUT_USD_PER_MILLION": "Infinity"}, "positive"),
        ({"REFACTRA_OPENAI_CONTEXT_TOKENS": "0"}, "positive"),
        ({"REFACTRA_OPENAI_CONTEXT_TOKENS": "1.5"}, "numbers"),
    ],
)
def test_unusable_model_settings_are_refused(model_env, settings, message):
    for name, value in settings.items():
        model_env.setenv(name, value)
    with pytest.raises(ValueError, match=message):
        pricing_from_env()
