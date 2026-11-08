from types import SimpleNamespace
import sqlite3
import pytest
from api import quota, usage

class StubClient:
    def __init__(self, should_fail=False, model='gpt-4o-mini'):
        self.calls = 0
        self.should_fail = should_fail
        self.model = model
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
    def with_options(self, **opts):
        assert opts == {'max_retries': 0}
        return self
    def create(self, **kwargs):
        self.calls += 1
        assert kwargs['max_tokens'] == 200
        if self.should_fail:
            raise TimeoutError('private text')
        return SimpleNamespace(model=self.model, usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))

@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setenv('YESTERBOX_USAGE_DB', str(tmp_path / 'usage.sqlite3'))
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.01')
    monkeypatch.setenv('YESTERBOX_AI_MONTHLY_USD', '0.05')
    monkeypatch.setenv('YESTERBOX_PRICED_MODEL', 'gpt-4o-mini')
    monkeypatch.setenv('YESTERBOX_PRICE_INPUT_PER_1M_USD', '1')
    monkeypatch.setenv('YESTERBOX_PRICE_OUTPUT_PER_1M_USD', '1')
    return tmp_path

def call(client):
    return quota.completion(client, model='gpt-4o-mini', max_tokens=200,
                            messages=[{'role':'user','content':'example'}])

def test_success_is_tracked_and_reservation_released(configured):
    with usage.usage_scope('a', operation='assessment'):
        call(StubClient())
    assert usage.summarize_owner('a')['calls'] == 1
    with sqlite3.connect(configured / 'usage.sqlite3') as db:
        assert db.execute('SELECT COUNT(*) FROM ai_budget_reservations').fetchone()[0] == 0

def test_budget_blocks_before_provider_call(configured, monkeypatch):
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.0001')
    client = StubClient()
    with usage.usage_scope('a', operation='assessment'):
        with pytest.raises(quota.BudgetExceeded):
            call(client)
    assert client.calls == 0

def test_account_isolation(configured, monkeypatch):
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.0005')
    client = StubClient()
    with usage.usage_scope('a', operation='assessment'):
        call(client)
        with pytest.raises(quota.BudgetExceeded):
            call(client)
    with usage.usage_scope('b', operation='assessment'):
        call(client)
    assert client.calls == 2

def test_provider_failure_holds_reservation(configured, monkeypatch):
    monkeypatch.setenv('YESTERBOX_AI_DAILY_USD', '0.0005')
    client = StubClient(should_fail=True)
    with usage.usage_scope('a', operation='draft_preview'):
        with pytest.raises(TimeoutError):
            call(client)
        with pytest.raises(quota.BudgetExceeded):
            call(client)
    assert client.calls == 1
    with sqlite3.connect(configured / 'usage.sqlite3') as db:
        assert db.execute("SELECT state FROM ai_budget_reservations").fetchone()[0] == 'unknown'

def test_missing_pricing_fails_closed(configured, monkeypatch):
    monkeypatch.delenv('YESTERBOX_PRICE_INPUT_PER_1M_USD')
    client = StubClient()
    with usage.usage_scope('a', operation='assessment'):
        with pytest.raises(quota.BudgetConfigurationError):
            call(client)
    assert client.calls == 0

def test_unpriced_historical_usage_fails_closed(configured):
    with usage.usage_scope('a', operation='assessment'):
        assert usage.record_response(SimpleNamespace(model='different',usage=SimpleNamespace(prompt_tokens=10,completion_tokens=1)))
        client = StubClient()
        with pytest.raises(quota.BudgetConfigurationError):
            call(client)
        assert client.calls == 0

def test_legacy_scope_unchanged(configured):
    client = StubClient()
    call(client)
    assert client.calls == 1


def test_two_draft_preview_calls_are_accounted_for(configured):
    """Extraction and composition each record usage for the same owner."""
    client = StubClient()

    with usage.usage_scope("preview-owner", operation="draft_preview"):
        # Simulated request extraction.
        call(client)

        # Simulated reply composition.
        call(client)

    assert client.calls == 2

    summary = usage.summarize_owner("preview-owner")

    assert summary["calls"] == 2
    assert summary["prompt_tokens"] == 200
    assert summary["completion_tokens"] == 40
    assert summary["fully_priced"] is True

    assert usage.summarize_owner("other-owner")["calls"] == 0

    with sqlite3.connect(configured / "usage.sqlite3") as db:
        records = db.execute(
            """
            SELECT owner_id, operation, model
            FROM openai_usage
            ORDER BY recorded_at
            """
        ).fetchall()

        assert len(records) == 2

        for owner_id, operation, model in records:
            assert owner_id == "preview-owner"
            assert operation == "draft_preview"
            assert model == "gpt-4o-mini"

        # Both confirmed calls must have released their reservations.
        outstanding = db.execute(
            "SELECT COUNT(*) FROM ai_budget_reservations"
        ).fetchone()[0]

        assert outstanding == 0


def test_second_draft_preview_call_failure_preserves_accounting(configured):
    """A failed second call must not erase first-call usage."""
    first_client = StubClient()
    second_client = StubClient(should_fail=True)

    with usage.usage_scope("partial-preview-owner", operation="draft_preview"):
        # Request extraction succeeds.
        call(first_client)

        # Reply composition has an uncertain provider outcome.
        with pytest.raises(TimeoutError):
            call(second_client)

    assert first_client.calls == 1
    assert second_client.calls == 1

    summary = usage.summarize_owner("partial-preview-owner")

    # The confirmed first call remains accounted for.
    assert summary["calls"] == 1
    assert summary["prompt_tokens"] == 100
    assert summary["completion_tokens"] == 20

    with sqlite3.connect(configured / "usage.sqlite3") as db:
        recorded = db.execute(
            """
            SELECT owner_id, operation
            FROM openai_usage
            """
        ).fetchall()

        assert recorded == [
            ("partial-preview-owner", "draft_preview")
        ]

        # The second call's outcome is uncertain, so its
        # budget reservation must remain outstanding.
        reservations = db.execute(
            """
            SELECT state
            FROM ai_budget_reservations
            """
        ).fetchall()

        assert reservations == [("unknown",)]


def test_three_draft_preview_calls_are_accounted_for(configured):
    """All three preview stages record usage for the same owner."""
    client = StubClient()

    with usage.usage_scope(
        "three-stage-owner",
        operation="draft_preview",
    ):
        # Request extraction.
        call(client)

        # Structured composition.
        call(client)

        # Semantic validation.
        call(client)

    assert client.calls == 3

    summary = usage.summarize_owner("three-stage-owner")

    assert summary["calls"] == 3
    assert summary["prompt_tokens"] == 300
    assert summary["completion_tokens"] == 60
    assert summary["fully_priced"] is True

    # No usage should leak to another account.
    assert usage.summarize_owner("different-owner")["calls"] == 0

    with sqlite3.connect(configured / "usage.sqlite3") as db:
        records = db.execute(
            """
            SELECT owner_id, operation, model
            FROM openai_usage
            """
        ).fetchall()

        assert len(records) == 3
        assert all(
            owner == "three-stage-owner"
            and operation == "draft_preview"
            and model == "gpt-4o-mini"
            for owner, operation, model in records
        )

        # Confirmed calls must release their reservations.
        outstanding = db.execute(
            "SELECT COUNT(*) FROM ai_budget_reservations"
        ).fetchone()[0]

        assert outstanding == 0


def test_third_draft_preview_call_failure_preserves_accounting(configured):
    """A failed semantic evaluation must preserve previous usage."""
    successful = StubClient()
    failing = StubClient(should_fail=True)

    with usage.usage_scope(
        "failed-validation-owner",
        operation="draft_preview",
    ):
        # Request extraction succeeds.
        call(successful)

        # Structured composition succeeds.
        call(successful)

        # Semantic evaluation fails at the provider.
        with pytest.raises(TimeoutError):
            call(failing)

    assert successful.calls == 2
    assert failing.calls == 1

    summary = usage.summarize_owner("failed-validation-owner")

    assert summary["calls"] == 2
    assert summary["prompt_tokens"] == 200
    assert summary["completion_tokens"] == 40

    with sqlite3.connect(configured / "usage.sqlite3") as db:
        records = db.execute(
            """
            SELECT owner_id, operation
            FROM openai_usage
            """
        ).fetchall()

        assert len(records) == 2
        assert all(
            record == ("failed-validation-owner", "draft_preview")
            for record in records
        )

        reservations = db.execute(
            """
            SELECT state
            FROM ai_budget_reservations
            """
        ).fetchall()

        # The uncertain third call retains its reservation.
        assert reservations == [("unknown",)]
