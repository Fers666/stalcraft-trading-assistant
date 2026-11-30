from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import redis.asyncio

from app.db import session
from app.models.models import MasterItem
from app.services.catalog import github_parser
from app.services.collector.client import stalcraft_client
from app.tasks import audit


NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


@pytest.mark.parametrize(
    "age, initial, history, lots, expected",
    [
        (timedelta(days=7, microseconds=-1), None, 0, 0, None),
        (timedelta(days=1), True, 0, 0, True),
        (timedelta(days=1), False, 0, 0, False),
        (timedelta(days=1), None, 1, None, True),
        (timedelta(days=1), None, 0, 1, True),
        (timedelta(days=7), None, 0, 0, False),
        (None, None, 0, 0, False),
        (timedelta(days=1), None, 404, None, False),
        (timedelta(days=1), None, 0, 404, False),
        (timedelta(days=1), True, 503, None, True),
    ],
)
def test_audit_updates_item_from_api(
    monkeypatch, age, initial, history, lots, expected,
):
    item = MasterItem(item_id="test-item", on_auction=initial)
    item.first_seen_at = NOW - age if age is not None else None
    result = Mock()
    result.scalars.return_value.all.return_value = [item]
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())

    @asynccontextmanager
    async def db_session():
        yield db

    def api_response(total):
        if total in (404, 503):
            request = httpx.Request("GET", "https://example.test/auction")
            return AsyncMock(side_effect=httpx.HTTPStatusError(
                "API error", request=request, response=httpx.Response(total, request=request),
            ))
        return AsyncMock(return_value={"total": total})

    history_request = api_response(history)
    lots_request = api_response(lots)
    redis_client = SimpleNamespace(
        aclose=AsyncMock(), connection_pool=SimpleNamespace(disconnect=AsyncMock()),
    )
    monkeypatch.setattr(session, "get_celery_db_session", db_session)
    monkeypatch.setattr(redis.asyncio, "from_url", lambda *args, **kwargs: redis_client)
    monkeypatch.setattr(stalcraft_client, "get_auction_history", history_request)
    monkeypatch.setattr(stalcraft_client, "get_auction_lots", lots_request)
    monkeypatch.setattr(audit, "datetime", FixedDatetime)
    monkeypatch.setattr(audit.asyncio, "sleep", AsyncMock())

    stats = audit.audit_auction_status.run(force_recheck=True)

    assert item.on_auction is expected
    if lots is None:
        lots_request.assert_not_awaited()
    else:
        lots_request.assert_awaited_once()
    if history == 503:
        assert item.auction_checked_at is None
        assert stats["errors"] == 1
        db.commit.assert_not_awaited()
    else:
        assert item.auction_checked_at == NOW
        assert item.history_total == (0 if history == 404 else history)
        assert item.lots_total == (0 if 404 in (history, lots) else lots)
        assert stats["checked"] == 1
        db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_catalog_sync_uses_insert_default_without_overwriting_first_seen_date(monkeypatch):
    response = Mock()
    response.json.return_value = [{}]
    client = AsyncMock()
    client.get.return_value = response

    @asynccontextmanager
    async def catalog_client(**kwargs):
        yield client

    monkeypatch.setattr(github_parser.httpx, "AsyncClient", catalog_client)
    monkeypatch.setattr(github_parser, "_parse_item", lambda entry: {"item_id": "test-item"})
    monkeypatch.setattr(github_parser, "_enrich_colors", AsyncMock())
    result = Mock()
    result.scalars.return_value = []
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock())

    await github_parser.sync_catalog(db)
    await github_parser.sync_catalog(db)

    table = MasterItem.__table__
    assert table.c.first_seen_at.server_default is not None
    for call in db.execute.await_args_list[::2]:
        upsert_sql = str(call.args[0])
        assert "ON CONFLICT" in upsert_sql
        assert "first_seen_at" not in upsert_sql
