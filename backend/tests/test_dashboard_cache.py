import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from app.api.v1 import data_router
from app.main import app, lifespan
from app.services.supabase_service import SupabaseService


@pytest.fixture(autouse=True)
def _clean_data_cache():
    data_router._data_cache.clear()
    data_router._inflight_snapshot_task = None
    yield
    data_router._data_cache.clear()
    data_router._inflight_snapshot_task = None


def test_invalidate_data_cache_clears_entities_and_snapshot():
    data_router.set_cached_data("libros", [{"id": "b1"}])
    data_router.set_cached_data("prestamos", [{"id": "p1"}])
    data_router.set_cached_data("usuarios", [{"id": "u1"}])
    data_router.set_cached_data("solicitudes_admin", [{"id": "s1"}])
    data_router.set_cached_data("solicitudes_user:u1", [{"id": "s1"}])
    data_router.set_cached_data("dashboard_snapshot", {"metrics": []}, ttl=60.0, stale_ttl=300.0)

    epoch_before = data_router._dashboard_cache_epoch
    data_router.invalidate_books_cache()
    assert data_router.get_cached_data("libros") is None
    assert "dashboard_snapshot" not in data_router._data_cache
    assert data_router._dashboard_cache_epoch == epoch_before + 1

    data_router.set_cached_data("dashboard_snapshot", {"metrics": []})
    data_router.invalidate_data_cache("prestamos")
    assert data_router.get_cached_data("prestamos") is None
    assert "dashboard_snapshot" not in data_router._data_cache

    data_router.set_cached_data("dashboard_snapshot", {"metrics": []})
    data_router.invalidate_data_cache("usuarios")
    assert data_router.get_cached_data("usuarios") is None
    assert "dashboard_snapshot" not in data_router._data_cache

    data_router.set_cached_data("dashboard_snapshot", {"metrics": []})
    data_router.invalidate_data_cache("solicitudes")
    assert data_router.get_cached_data("solicitudes_admin") is None
    assert data_router.get_cached_data("solicitudes_user:u1") is None
    assert "dashboard_snapshot" not in data_router._data_cache


@pytest.mark.asyncio
async def test_singleflight_deduplicates_concurrent_dashboard_computations():
    calls = 0

    async def fake_catalog_for_dashboard():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return [{"id": "1", "titulo": "Clean Code", "clasificacion_dewey": "000", "ejemplares": [{"estado": "disponible"}]}]

    with (
        patch.object(data_router.supabase_service, "get_catalog_for_dashboard", side_effect=fake_catalog_for_dashboard),
        patch.object(data_router.supabase_service, "get_loans", AsyncMock(return_value=[])),
        patch.object(data_router.supabase_service, "get_users", AsyncMock(return_value=[])),
        patch.object(data_router, "_fetch_solicitudes_admin_raw", AsyncMock(return_value=[])),
    ):
        results = await asyncio.gather(
            data_router._get_or_compute_dashboard_snapshot(),
            data_router._get_or_compute_dashboard_snapshot(),
            data_router._get_or_compute_dashboard_snapshot(),
            data_router._get_or_compute_dashboard_snapshot(),
        )

    assert calls == 1
    assert len(results) == 4
    assert all(r["metrics"][0]["value"] == 1 for r in results)


@pytest.mark.asyncio
async def test_swr_inflight_does_not_overwrite_cache_after_invalidation():
    async def slow_catalog():
        await asyncio.sleep(0.05)
        return [{"id": "old", "titulo": "Libro Viejo", "clasificacion_dewey": "000", "ejemplares": []}]

    with (
        patch.object(data_router.supabase_service, "get_catalog_for_dashboard", side_effect=slow_catalog),
        patch.object(data_router.supabase_service, "get_loans", AsyncMock(return_value=[])),
        patch.object(data_router.supabase_service, "get_users", AsyncMock(return_value=[])),
        patch.object(data_router, "_fetch_solicitudes_admin_raw", AsyncMock(return_value=[])),
    ):
        inflight = asyncio.create_task(data_router._build_dashboard_snapshot())
        await asyncio.sleep(0.01)
        data_router.invalidate_data_cache("libros")
        stale_result = await inflight

    assert stale_result["metrics"][0]["value"] == 1
    assert "dashboard_snapshot" not in data_router._data_cache


@pytest.mark.asyncio
async def test_supabase_service_client_reuse_and_close():
    svc = SupabaseService()
    c1 = await svc._get_client()
    c2 = await svc._get_client()
    assert c1 is c2
    assert not c1.is_closed

    await svc.close()
    assert c1.is_closed
    assert svc._client is None


@pytest.mark.asyncio
async def test_fastapi_lifespan_closes_supabase_client():
    with (
        patch("app.main.warmup_dashboard_cache", AsyncMock()),
        patch("app.main.supabase_service.close", AsyncMock()) as mock_close,
    ):
        async with lifespan(app):
            pass
        mock_close.assert_awaited_once()
