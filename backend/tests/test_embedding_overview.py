"""Unit tests for /api/memory/embeddings/overview, model-aware backfill, and retry-failed."""

import asyncio
import contextlib
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import database, embedding_worker, llm_analysis  # noqa: E402
from app.routers import system as system_router  # noqa: E402


class _FakeConn:
    def __init__(self, *, fetch_rows=None, fetchval_values=None, fetchrow_value=None):
        self.fetch_rows = list(fetch_rows or [])
        self.fetchval_values = list(fetchval_values or [])
        self.fetchrow_value = fetchrow_value
        self.calls = []

    async def fetch(self, sql, *args):
        self.calls.append(("fetch", sql, args))
        if self.fetch_rows:
            return self.fetch_rows.pop(0)
        return []

    async def fetchval(self, sql, *args):
        self.calls.append(("fetchval", sql, args))
        if self.fetchval_values:
            return self.fetchval_values.pop(0)
        return 0

    async def fetchrow(self, sql, *args):
        self.calls.append(("fetchrow", sql, args))
        return self.fetchrow_value

    async def execute(self, sql, *args):
        self.calls.append(("execute", sql, args))
        return "OK"

    def transaction(self):
        return _AcquireCtx(self)


class _AcquireCtx:
    def __init__(self, conn):
        self.conn = conn

    async def __aenter__(self):
        return self.conn

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakePool:
    def __init__(self, conn):
        self.conn = conn

    def acquire(self):
        return _AcquireCtx(self.conn)


class EmbeddingWorkerModelIdTests(unittest.TestCase):
    def test_worker_passes_model_id_when_present_and_omits_when_absent(self):
        calls = []

        async def fake_embedder(*args, **kwargs):
            calls.append((args, kwargs))
            return {"status": "ok", "vector": [0.1, 0.2], "model_id": kwargs.get("model_id", 1), "dimensions": 2}

        async def scenario():
            w = embedding_worker.EmbeddingWorker(poll_interval=0.01)
            w.embedder = fake_embedder
            w._persist_embedding = mock.AsyncMock()
            w._fill_from_persistence = mock.AsyncMock(return_value=0)

            await w.queue.put({"content": "with-model", "model_id": 7})
            await w.queue.put({"content": "without-model"})

            task = asyncio.create_task(w._run())
            await asyncio.wait_for(w.queue.join(), timeout=2.0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        assert calls == [
            (("with-model",), {"model_id": 7}),
            (("without-model",), {}),
        ]


class EmbeddingOverviewRouterTests(unittest.TestCase):
    def test_overview_returns_models_counts_progress_and_items(self):
        llm_cfg = {
            "providers": [{"id": 1, "name": "Voyage", "base_url": "https://api.voyageai.com/v1", "enabled": True}],
            "models": [
                {
                    "id": 3,
                    "provider_id": 1,
                    "name": "voyage-4-lite",
                    "model_type": "embedding",
                    "dimensions": 2048,
                    "enabled": True,
                }
            ],
        }
        job_rows = [{"status": "pending", "cnt": 2}, {"status": "failed", "cnt": 1}]
        item_rows = [
            {
                "source": "trade",
                "source_id": "10",
                "symbol": "BTCTRY",
                "strategy": "a5",
                "ts": 1700000000.0,
                "status": "missing",
                "summary": "take_profit",
            }
        ]
        conn = _FakeConn(
            fetch_rows=[job_rows, item_rows],
            fetchval_values=[5, 3, 2, 1, "timeout", 5],
            fetchrow_value={"documents": 3, "ready": 3},
        )
        pool = _FakePool(conn)

        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(database, "get_llm_config", mock.AsyncMock(return_value=llm_cfg)))
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_embedding_token_usage",
                        mock.AsyncMock(
                            return_value={
                                "total_tokens": 12500,
                                "requests": 4,
                                "reset_at": None,
                                "updated_at": 1700000000.0,
                            }
                        ),
                    )
                )
                stack.enter_context(mock.patch.object(system_router, "_main_pg_pool", return_value=pool))
                return await system_router.memory_embeddings_overview(tab="missing", source="all", limit=50, offset=0)

        out = asyncio.run(scenario())
        assert out["enabled"] is True
        assert out["selected_model_id"] == 3
        assert out["models"][0]["name"] == "voyage-4-lite"
        assert out["models"][0]["is_voyage"] is True
        assert out["token_usage"]["total_tokens"] == 12500
        assert out["token_usage"]["free_quota_tokens"] == 200_000_000
        assert out["token_usage"]["remaining_estimated_tokens"] == 200_000_000 - 12500
        assert out["token_usage"]["dashboard_url"] == "https://dash.voyageai.com/"
        assert out["progress"]["total_sources"] == 8
        assert out["progress"]["total_embedded"] == 3
        assert out["progress"]["total_missing"] == 5
        assert out["progress"]["active"] is True
        assert out["jobs"]["failed"] == 1
        assert out["jobs"]["last_error"] == "timeout"
        assert len(out["items"]) == 1
        assert out["items"][0]["symbol"] == "BTCTRY"
        assert any(c[0] == "execute" and "max_parallel_workers_per_gather = 0" in c[1] for c in conn.calls)

    def test_backfill_validates_model_and_enqueues_missing_with_model_id(self):
        conn = _FakeConn(
            fetch_rows=[
                [{"id": 11, "symbol": "ETHTRY", "strategy": "s1", "exit_time": 1700000100.0, "pnl": 10.0}],
                [{"id": 22, "symbol": "SOLTRY", "strategy": "s2", "timestamp": 1700000200.0}],
            ]
        )
        pool = _FakePool(conn)
        enqueued_docs = []

        async def fake_enqueue(doc):
            enqueued_docs.append(doc)
            return True

        def run_inline(coro_fn, name, single_pass=True):
            return asyncio.create_task(coro_fn())

        async def scenario():
            system_router._embedding_backfill["status"] = "idle"
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("app.api_common.require_admin", lambda req: None))
                stack.enter_context(mock.patch.object(system_router, "_main_pg_pool", return_value=pool))
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_embedding_llm_config",
                        mock.AsyncMock(return_value={"model": {"id": 9, "name": "voyage-4-lite"}, "provider": {}}),
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_compatible_embedding_model_ids",
                        mock.AsyncMock(return_value=[9]),
                    )
                )
                stack.enter_context(
                    mock.patch.object(system_router.embedding_worker, "enqueue_persistent", fake_enqueue)
                )
                stack.enter_context(mock.patch.object(system_router, "_start_background", run_inline))
                res = await system_router.memory_backfill(payload={"model_id": 9, "only_missing": True}, request=None)
                for _ in range(5):
                    await asyncio.sleep(0)
                return res

        res = asyncio.run(scenario())
        assert res["ok"] is True
        assert res["model_id"] == 9
        assert len(enqueued_docs) == 2
        assert all(doc["model_id"] == 9 for doc in enqueued_docs)

    def test_retry_failed_resets_failed_jobs(self):
        conn = _FakeConn(fetch_rows=[[{"id": 101}, {"id": 102}]])
        pool = _FakePool(conn)

        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("app.api_common.require_admin", lambda req: None))
                stack.enter_context(mock.patch.object(system_router, "_main_pg_pool", return_value=pool))
                stack.enter_context(
                    mock.patch.object(
                        system_router.embedding_worker,
                        "_fill_from_persistence",
                        mock.AsyncMock(return_value=2),
                    )
                )
                return await system_router.retry_failed_embeddings(request=None)

        out = asyncio.run(scenario())
        assert out == {"ok": True, "retried": 2}

    def test_reset_usage_endpoint(self):
        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("app.api_common.require_admin", lambda req: None))
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "reset_embedding_token_usage",
                        mock.AsyncMock(
                            return_value={
                                "total_tokens": 0,
                                "requests": 0,
                                "reset_at": 1700000999.0,
                                "updated_at": 1700000999.0,
                            }
                        ),
                    )
                )
                return await system_router.reset_embedding_usage(payload={"model_id": 3}, request=None)

        out = asyncio.run(scenario())
        assert out["ok"] is True
        assert out["usage"]["total_tokens"] == 0

    def test_embedding_records_usage_tokens(self):
        import json

        class _FakeResp:
            status = 200

            def __init__(self, body):
                self._raw = json.dumps(body).encode("utf-8")

            def read(self):
                return self._raw

        recorded = []

        async def fake_record(model_id, tokens):
            recorded.append((model_id, tokens))

        async def fake_open(req, timeout=None):
            return _FakeResp({"data": [{"embedding": [0.1, 0.2]}], "usage": {"total_tokens": 420}})

        async def scenario():
            llm_analysis._EMBED_CACHE.clear()
            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_embedding_llm_config",
                        mock.AsyncMock(
                            return_value={
                                "model": {
                                    "id": 55,
                                    "name": "voyage-4-lite",
                                    "model_type": "embedding",
                                    "dimensions": 2,
                                },
                                "provider": {"base_url": "https://api.voyageai.com/v1", "api_key_encrypted": "enc"},
                            }
                        ),
                    )
                )
                stack.enter_context(mock.patch.object(llm_analysis, "_validate_provider_url_sync", lambda u: u))
                stack.enter_context(mock.patch.object(llm_analysis, "decrypt_key", lambda *a, **k: "key"))
                stack.enter_context(mock.patch.object(llm_analysis, "safe_provider_open", fake_open))
                stack.enter_context(mock.patch.object(database, "record_embedding_token_usage", fake_record))
                return await llm_analysis.embedding("ornek metin")

        out = asyncio.run(scenario())
        assert out["status"] == "ok"
        assert out["usage_tokens"] == 420
        assert recorded == [(55, 420)]

    def test_embedding_batch_sends_list_and_records_usage(self):
        import json

        class _FakeResp:
            status = 200

            def __init__(self, body):
                self._raw = json.dumps(body).encode("utf-8")

            def read(self):
                return self._raw

        captured = []
        recorded = []

        async def fake_record(model_id, tokens):
            recorded.append((model_id, tokens))

        async def fake_open(req, timeout=None):
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeResp(
                {
                    "data": [
                        {"index": 1, "embedding": [0.3, 0.4]},
                        {"index": 0, "embedding": [0.1, 0.2]},
                    ],
                    "usage": {"total_tokens": 850},
                }
            )

        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_embedding_llm_config",
                        mock.AsyncMock(
                            return_value={
                                "model": {
                                    "id": 55,
                                    "name": "voyage-4-lite",
                                    "model_type": "embedding",
                                    "dimensions": 2,
                                },
                                "provider": {"base_url": "https://api.voyageai.com/v1", "api_key_encrypted": "enc"},
                            }
                        ),
                    )
                )
                stack.enter_context(mock.patch.object(llm_analysis, "_validate_provider_url_sync", lambda u: u))
                stack.enter_context(mock.patch.object(llm_analysis, "decrypt_key", lambda *a, **k: "key"))
                stack.enter_context(mock.patch.object(llm_analysis, "safe_provider_open", fake_open))
                stack.enter_context(mock.patch.object(database, "record_embedding_token_usage", fake_record))
                return await llm_analysis.embedding_batch(["birinci", "ikinci"], model_id=55)

        out = asyncio.run(scenario())
        assert out["status"] == "ok"
        assert captured[0]["input"] == ["birinci", "ikinci"]
        assert captured[0]["output_dimension"] == 2
        assert out["vectors"] == [[0.1, 0.2], [0.3, 0.4]]
        assert out["usage_tokens"] == 850
        assert recorded == [(55, 850)]

    def test_worker_processes_same_model_items_in_batch(self):
        batch_calls = []
        single_calls = []

        async def fake_single(*args, **kwargs):
            single_calls.append((args, kwargs))
            return {"status": "ok", "vector": [0.1, 0.2], "model_id": 7, "dimensions": 2}

        async def fake_batch(texts, model_id=None):
            batch_calls.append((list(texts), model_id))
            return {
                "status": "ok",
                "model": "voyage-4-lite",
                "model_id": model_id,
                "dimensions": 2,
                "vectors": [[0.1, 0.2] for _ in texts],
            }

        async def scenario():
            w = embedding_worker.EmbeddingWorker(poll_interval=0.01, batch_size=64)
            w.embedder = fake_single
            w.batch_embedder = fake_batch
            w._persist_embedding = mock.AsyncMock()
            w._fill_from_persistence = mock.AsyncMock(return_value=0)

            for i in range(3):
                await w.queue.put({"content": f"doc-{i}", "model_id": 7})

            task = asyncio.create_task(w._run())
            await asyncio.wait_for(w.queue.join(), timeout=2.0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario())
        assert batch_calls == [(["doc-0", "doc-1", "doc-2"], 7)]
        assert single_calls == []

    def test_backfill_trades_only_scope_skips_signals(self):
        conn = _FakeConn(
            fetch_rows=[
                [{"id": 11, "symbol": "ETHTRY", "strategy": "s1", "exit_time": 1700000100.0, "pnl": 10.0}],
            ]
        )
        pool = _FakePool(conn)
        enqueued_docs = []

        async def fake_enqueue(doc):
            enqueued_docs.append(doc)
            return True

        def run_inline(coro_fn, name, single_pass=True):
            return asyncio.create_task(coro_fn())

        async def scenario():
            system_router._embedding_backfill["status"] = "idle"
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("app.api_common.require_admin", lambda req: None))
                stack.enter_context(mock.patch.object(system_router, "_main_pg_pool", return_value=pool))
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_embedding_llm_config",
                        mock.AsyncMock(return_value={"model": {"id": 9, "name": "voyage-4-lite"}, "provider": {}}),
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "get_compatible_embedding_model_ids",
                        mock.AsyncMock(return_value=[9]),
                    )
                )
                stack.enter_context(
                    mock.patch.object(system_router.embedding_worker, "enqueue_persistent", fake_enqueue)
                )
                stack.enter_context(mock.patch.object(system_router, "_start_background", run_inline))
                res = await system_router.memory_backfill(
                    payload={"model_id": 9, "only_missing": True, "scope": "trades_only"},
                    request=None,
                )
                for _ in range(5):
                    await asyncio.sleep(0)
                return res

        res = asyncio.run(scenario())
        assert res["ok"] is True
        assert res["scope"] == "trades_only"
        assert len(enqueued_docs) == 1
        assert enqueued_docs[0]["source_type"] == "trade_historical"

    def test_clear_queue_and_clear_failed_endpoints(self):
        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("app.api_common.require_admin", lambda req: None))
                stack.enter_context(
                    mock.patch.object(
                        system_router.embedding_worker,
                        "clear_queue",
                        mock.AsyncMock(return_value={"cleared_ram": 5, "cleared_queue": 120, "cleared_failed": 0}),
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        system_router.embedding_worker,
                        "clear_failed",
                        mock.AsyncMock(return_value=178740),
                    )
                )
                q_res = await system_router.clear_embedding_queue(payload={"include_failed": False}, request=None)
                f_res = await system_router.clear_failed_embeddings(request=None)
                return q_res, f_res

        q_res, f_res = asyncio.run(scenario())
        assert q_res == {"ok": True, "cleared_ram": 5, "cleared_queue": 120, "cleared_failed": 0}
        assert f_res == {"ok": True, "deleted": 178740}

    def test_import_csv_parses_models_and_reports_unmatched(self):
        csv_text = (
            '"date","organization_name","project_id","project_name","api_key_id","api_key_name","event_type","model","text_token_total","pixel_total","files_GiB","num_of_requests"\n'
            '"2026-11-12","org","p","default","k","A","sync","voyage-3.5",171700,0,,6\n'
            '"2026-11-12","org","p","default","k","A","sync","voyage-4-lite",172403,0,,36\n'
            '"2026-11-13","org","p","default","k","A","sync","voyage-4-lite",1000,0,,4\n'
        )
        llm_cfg = {
            "providers": [{"id": 1, "name": "Voyage", "enabled": True}],
            "models": [{"id": 3, "provider_id": 1, "name": "voyage-4-lite", "model_type": "embedding"}],
        }
        stored = {}

        class _FakeSqlConn:
            def execute(self, sql, params=()):
                if sql.startswith("SELECT"):
                    val = stored.get("val")
                    return mock.Mock(fetchone=lambda: (val,) if val is not None else None)
                stored["val"] = params[1]
                return mock.Mock()

            def commit(self):
                return None

        async def fake_run_db(fn):
            return fn(_FakeSqlConn())

        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(database, "get_llm_config", mock.AsyncMock(return_value=llm_cfg)))
                stack.enter_context(mock.patch.object(database, "_run_db", fake_run_db))
                return await database.import_embedding_token_usage_csv(csv_text)

        out = asyncio.run(scenario())
        assert out["rows_parsed"] == 3
        assert out["matched"]["voyage-4-lite"]["total_tokens"] == 173403
        assert out["matched"]["voyage-4-lite"]["requests"] == 40
        assert out["unmatched"]["voyage-3.5"]["total_tokens"] == 171700

    def test_pick_voyage4_quota_model_rotates_when_limit_reached(self):
        llm_cfg = {
            "providers": [{"id": 1, "name": "Voyage", "enabled": True}],
            "models": [
                {
                    "id": 3,
                    "provider_id": 1,
                    "name": "voyage-4-lite",
                    "model_type": "embedding",
                    "dimensions": 2048,
                    "enabled": True,
                },
                {
                    "id": 4,
                    "provider_id": 1,
                    "name": "voyage-4",
                    "model_type": "embedding",
                    "dimensions": 2048,
                    "enabled": True,
                },
            ],
        }

        async def fake_usage(mid):
            return {"total_tokens": 196_000_000 if int(mid) == 3 else 1000}

        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(database, "get_llm_config", mock.AsyncMock(return_value=llm_cfg)))
                stack.enter_context(mock.patch.object(database, "get_embedding_token_usage", fake_usage))
                return await database.pick_voyage4_quota_model(3)

        picked = asyncio.run(scenario())
        assert picked == 4

    def test_import_csv_endpoint(self):
        async def scenario():
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch("app.api_common.require_admin", lambda req: None))
                stack.enter_context(
                    mock.patch.object(
                        database,
                        "import_embedding_token_usage_csv",
                        mock.AsyncMock(
                            return_value={"rows_parsed": 2, "matched": {"voyage-4-lite": {}}, "unmatched": {}}
                        ),
                    )
                )
                return await system_router.import_embedding_usage_csv(
                    payload={"csv_text": "model,text_token_total\n"}, request=None
                )

        out = asyncio.run(scenario())
        assert out["ok"] is True
        assert out["rows_parsed"] == 2
