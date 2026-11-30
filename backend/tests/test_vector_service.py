import pytest
import httpx
from app.services.vector_service import VectorService


class _FakeResponse:
    def __init__(self, status_code: int, payload):
        self.status_code = status_code
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


@pytest.mark.asyncio
async def test_get_fresh_inventory_retries_after_timeout(monkeypatch):
    calls = {"count": 0}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None):
            calls["count"] += 1
            if calls["count"] == 1:
                raise httpx.ReadTimeout("")
            return _FakeResponse(
                200,
                [
                    {"libro_id": "book-1", "estado": "disponible"},
                    {"libro_id": "book-1", "estado": "prestado"},
                ],
            )

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    result = await VectorService.get_fresh_inventory(["book-1", "book-1"])
    assert calls["count"] == 2
    assert result == {"book-1": {"disponibles": 1, "totales": 2}}


@pytest.mark.asyncio
async def test_get_fresh_inventory_logs_exception_type_when_message_empty(monkeypatch, capsys):
    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None):
            raise httpx.ReadTimeout("")

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    result = await VectorService.get_fresh_inventory(["book-1"])
    captured = capsys.readouterr().out
    assert "(ReadTimeout):" in captured
    assert "ReadTimeout" in captured
    assert result == {"book-1": {"disponibles": 0, "totales": 0}}


@pytest.mark.asyncio
async def test_get_fresh_inventory_chunks_large_batches(monkeypatch):
    urls = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None):
            urls.append(url)
            return _FakeResponse(200, [])

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)

    ids = [f"book-{i}" for i in range(60)]
    result = await VectorService.get_fresh_inventory(ids)
    assert len(urls) == 2
    assert len(result) == 60
