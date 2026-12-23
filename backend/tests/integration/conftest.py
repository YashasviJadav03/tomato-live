from uuid import uuid4

import pytest


@pytest.fixture(autouse=True)
def isolate_rate_limit_namespace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_NAMESPACE", f"tomato:test:{uuid4().hex}")
