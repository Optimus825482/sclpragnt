"""Non-blocking memory embedding worker for PostgreSQL/pgvector."""

import asyncio, json, time
from .memory_service import build_document, upsert_document, save_embedding, link_contradictions


class EmbeddingWorker:
    def __init__(self, max_queue=1000, poll_interval=2.0, batch_size=128, concurrency=1):
        self.queue = asyncio.Queue(maxsize=max_queue)
        self.poll_interval = max(0.01, float(poll_interval))
        self.batch_size = max(1, int(batch_size))
        self.concurrency = max(1, int(concurrency))
        self.task = None
        self.tasks = []
        self.pool = None
        self.embedder = None
        self.batch_embedder = None
        self._fill_lock = asyncio.Lock()
        # EMB-01: eşzamanlı iki `start()` çağrısı `self.task`i ikisi de
        # `done()` görebilir ve İKİ `_run` görevi üretir; ikisi de aynı
        # job'ları çekmeye çalışır. Başlatma kilit altına alınır.
        self._start_lock = asyncio.Lock()
        self.stats = {"queued": 0, "processed": 0, "failed": 0, "last_error": None, "last_processed_at": None}

    async def start(self, pool, embedder, batch_embedder=None, concurrency=None):
        self.pool, self.embedder, self.batch_embedder = pool, embedder, batch_embedder
        if concurrency is not None:
            self.concurrency = max(1, int(concurrency))
        async with self._start_lock:
            self.tasks = [t for t in self.tasks if t and not t.done()]
            if not self.tasks:
                await self._recover_interrupted_jobs()
                try:
                    await self._fill_from_persistence()
                except Exception as exc:
                    # DB başlangıçta erişilemezse worker görevi yine de başlatılır;
                    # _run döngüsü DB döndüğünde işleri devralır.
                    import logging

                    logging.getLogger("scalper.embedding").warning(
                        "Başlangıç fill_from_persistence hatası (daha sonra tekrarlacak): %s", exc, exc_info=True
                    )
                self.tasks = [
                    asyncio.create_task(self._run(), name=f"embedding-worker-{i}") for i in range(self.concurrency)
                ]
                self.task = self.tasks[0]

    async def stop(self):
        all_tasks = [t for t in self.tasks if t]
        if self.task and self.task not in all_tasks:
            all_tasks.append(self.task)
        for t in all_tasks:
            t.cancel()
        if all_tasks:
            await asyncio.gather(*all_tasks, return_exceptions=True)
        self.tasks = []
        self.task = None

    async def enqueue_persistent(self, document):
        """Persist first, then wake the in-process worker; jobs survive deploys."""
        if not self.pool or not document:
            return False
        try:
            async with self.pool.acquire() as conn:
                await conn.fetchrow(
                    """INSERT INTO embedding_jobs(document) VALUES($1::jsonb)
                       RETURNING id""",
                    json.dumps(document, ensure_ascii=False, default=str),
                )
            await self._fill_from_persistence()
            return True
        except Exception as exc:
            self.stats["failed"] += 1
            self.stats["last_error"] = str(exc)
            return False

    async def _recover_interrupted_jobs(self):
        """A new process owns no queued work, so make interrupted rows claimable."""
        async with self.pool.acquire() as conn:
            await conn.execute("""UPDATE embedding_jobs SET status='pending', locked_at=NULL
                WHERE status='queued'
                   OR (status='processing' AND locked_at < now() - interval '10 minutes')""")

    async def _claim_pending_jobs(self, limit):
        if limit <= 0:
            return []
        claimed = []
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT id, document FROM embedding_jobs
                WHERE status='pending' AND available_at <= now()
                ORDER BY created_at LIMIT $1""",
                limit,
            )
            for row in rows:
                locked = await conn.fetchrow(
                    """UPDATE embedding_jobs
                    SET status='queued', locked_at=now()
                    WHERE id=$1 AND status='pending'
                    RETURNING id""",
                    int(row["id"]),
                )
                if not locked:
                    continue
                document = row["document"]
                if isinstance(document, str):
                    document = json.loads(document)
                else:
                    document = dict(document)
                claimed.append({"job_id": int(row["id"]), "document": document})
        return claimed

    async def _fill_from_persistence(self):
        """Keep the bounded RAM queue fed from the durable queue."""
        if not self.pool:
            return 0
        async with self._fill_lock:
            capacity = self.queue.maxsize - self.queue.qsize()
            jobs = await self._claim_pending_jobs(capacity)
            for job in jobs:
                self.queue.put_nowait(job)
                self.stats["queued"] += 1
            return len(jobs)

    async def _mark_processing(self, job_id):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE embedding_jobs SET status='processing', attempts=attempts+1,
                locked_at=now(), last_error=NULL WHERE id=$1""",
                job_id,
            )

    async def _mark_completed(self, job_id):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE embedding_jobs SET status='completed', completed_at=now(),
                locked_at=NULL WHERE id=$1""",
                job_id,
            )

    async def _mark_failed(self, job_id, error):
        async with self.pool.acquire() as conn:
            await conn.execute(
                """UPDATE embedding_jobs SET status=CASE WHEN attempts >= 3 THEN 'failed' ELSE 'pending' END,
                available_at=now() + CASE WHEN attempts >= 3 THEN interval '0 seconds' ELSE interval '30 seconds' END,
                locked_at=NULL, last_error=$2 WHERE id=$1""",
                job_id,
                str(error),
            )

    async def _persist_embedding(self, document, vector_result):
        async with self.pool.acquire() as conn:
            document_id = await upsert_document(conn, document, vector_result.get("model_id"))
            await save_embedding(
                conn,
                document_id,
                int(vector_result.get("model_id") or 0),
                vector_result["vector"],
                int(vector_result["dimensions"]),
            )
            await link_contradictions(conn, document_id, document)

    async def clear_queue(self, include_failed: bool = False) -> dict:
        drained = 0
        while True:
            try:
                self.queue.get_nowait()
                self.queue.task_done()
                drained += 1
            except asyncio.QueueEmpty:
                break
        cleared_db = 0
        cleared_failed = 0
        if self.pool:
            async with self.pool.acquire() as conn:
                cleared_db = int(
                    await conn.fetchval(
                        "WITH d AS (DELETE FROM embedding_jobs WHERE status IN ('pending', 'queued') RETURNING 1) SELECT COUNT(*) FROM d"
                    )
                    or 0
                )
                if include_failed:
                    cleared_failed = int(
                        await conn.fetchval(
                            "WITH d AS (DELETE FROM embedding_jobs WHERE status = 'failed' RETURNING 1) SELECT COUNT(*) FROM d"
                        )
                        or 0
                    )
        return {"cleared_ram": drained, "cleared_queue": cleared_db, "cleared_failed": cleared_failed}

    async def clear_failed(self) -> int:
        if not self.pool:
            return 0
        async with self.pool.acquire() as conn:
            return int(
                await conn.fetchval(
                    "WITH d AS (DELETE FROM embedding_jobs WHERE status = 'failed' RETURNING 1) SELECT COUNT(*) FROM d"
                )
                or 0
            )

    @staticmethod
    def _unpack_item(item):
        job_id = item.get("job_id") if isinstance(item, dict) and "document" in item else None
        document = item.get("document") if job_id is not None else item
        doc_model_id = document.get("model_id") if isinstance(document, dict) else None
        return job_id, document, (int(doc_model_id) if doc_model_id is not None else None)

    async def _process_single(self, job_id, document, doc_model_id):
        try:
            last_error = None
            for attempt in range(3):
                if job_id is not None:
                    await self._mark_processing(job_id)
                try:
                    if doc_model_id is not None:
                        vector_result = await self.embedder(document["content"], model_id=doc_model_id)
                    else:
                        vector_result = await self.embedder(document["content"])
                    if vector_result.get("status") != "ok":
                        raise RuntimeError(vector_result.get("error", "embedding failed"))
                    vector = vector_result.get("vector")
                    if not vector:
                        raise RuntimeError("embedding provider vector döndürmedi")
                    await self._persist_embedding(document, vector_result)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (2**attempt))
            if last_error:
                raise last_error
            if job_id is not None:
                await self._mark_completed(job_id)
            self.stats["processed"] += 1
            self.stats["last_processed_at"] = time.time()
        except Exception as exc:
            self.stats["failed"] += 1
            self.stats["last_error"] = str(exc)
            if job_id is not None:
                await self._mark_failed(job_id, exc)

    async def _persist_embedding_batch(self, batch, res, vectors):
        async with self.pool.acquire() as conn, conn.transaction():
            model_id = res.get("model_id")
            dims = res.get("dimensions")
            completed_ids = []
            for (job_id, doc, _), vec in zip(batch, vectors):
                doc_id = await upsert_document(conn, doc, model_id)
                await save_embedding(conn, doc_id, int(model_id or 0), vec, int(dims or len(vec)))
                await link_contradictions(conn, doc_id, doc)
                if job_id is not None:
                    completed_ids.append(int(job_id))
            if completed_ids:
                await conn.execute(
                    """UPDATE embedding_jobs SET status='completed', completed_at=now(), locked_at=NULL
                       WHERE id = ANY($1::bigint[])""",
                    completed_ids,
                )

    async def _process_batch(self, batch):
        batch_model_id = batch[0][2]
        texts = [doc["content"] for _, doc, _ in batch]
        for attempt in range(3):
            for job_id, _, _ in batch:
                if job_id is not None:
                    await self._mark_processing(job_id)
            try:
                res = await self.batch_embedder(texts, model_id=batch_model_id)
                if res.get("status") != "ok":
                    raise RuntimeError(res.get("error", "batch embedding failed"))
                vectors = res.get("vectors")
                if not isinstance(vectors, list) or len(vectors) != len(batch):
                    raise RuntimeError("batch embedding vector sayısı uyumsuz")
                if self.pool is not None:
                    await self._persist_embedding_batch(batch, res, vectors)
                else:
                    for (job_id, doc, _), vec in zip(batch, vectors):
                        vector_result = {
                            "status": "ok",
                            "model": res.get("model"),
                            "model_id": res.get("model_id"),
                            "dimensions": res.get("dimensions") or len(vec),
                            "vector": vec,
                        }
                        await self._persist_embedding(doc, vector_result)
                        if job_id is not None:
                            await self._mark_completed(job_id)
                self.stats["processed"] += len(batch)
                self.stats["last_processed_at"] = time.time()
                return
            except Exception:
                if attempt < 2:
                    await asyncio.sleep(0.5 * (2**attempt))
        # Batch başarısız olursa tekli işlemeye düş; tek bir bozuk kayıt diğerlerini yakmasın.
        for job_id, doc, doc_model_id in batch:
            await self._process_single(job_id, doc, doc_model_id)

    async def _run(self):
        deferred = None
        while True:
            await self._fill_from_persistence()
            if deferred is not None:
                first_raw = deferred
                deferred = None
            else:
                try:
                    first_raw = await asyncio.wait_for(self.queue.get(), timeout=self.poll_interval)
                except asyncio.TimeoutError:
                    continue

            batch = [self._unpack_item(first_raw)]
            if self.batch_embedder is not None and self.batch_size > 1:
                first_model = batch[0][2]
                while len(batch) < self.batch_size:
                    try:
                        nxt_raw = self.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    nxt = self._unpack_item(nxt_raw)
                    if nxt[2] == first_model:
                        batch.append(nxt)
                    else:
                        deferred = nxt_raw
                        break

            try:
                if len(batch) > 1 and self.batch_embedder is not None:
                    await self._process_batch(batch)
                else:
                    job_id, doc, doc_model_id = batch[0]
                    await self._process_single(job_id, doc, doc_model_id)
            finally:
                for _ in batch:
                    self.queue.task_done()

    def snapshot(self):
        return {
            **self.stats,
            "pending": self.queue.qsize(),
            "batch_size": self.batch_size,
            "concurrency": self.concurrency,
            "running": any(t and not t.done() for t in self.tasks) or bool(self.task and not self.task.done()),
        }


worker = EmbeddingWorker()


def signal_document(signal):
    return build_document(
        layer="strategy" if signal.get("strategy") else "system",
        scope=signal.get("symbol") or "global",
        symbol=signal.get("symbol"),
        strategy=signal.get("strategy"),
        source_type="signal",
        source_id=str(signal.get("id") or signal.get("timestamp")),
        content=json.dumps(signal, ensure_ascii=False, default=str),
        metadata=signal,
    )


def trade_document(event, symbol, payload, signal):
    data = {"event": event, "symbol": symbol, "trade": payload, "signal": signal}
    if event in {"exit", "historical"}:
        # A malformed pnl string must degrade to a flat outcome, not crash the
        # trade-close path before the document reaches the durable queue.
        try:
            pnl_value = float(payload.get("pnl") or 0)
        except (TypeError, ValueError):
            pnl_value = 0.0
        data["outcome"] = "profit" if pnl_value > 0 else "loss" if pnl_value < 0 else "flat"
    return build_document(
        layer="trade",
        scope=symbol,
        symbol=symbol,
        strategy=payload.get("strategy"),
        source_type=f"trade_{event}",
        source_id=str(payload.get("id") or signal.get("timestamp")),
        content=json.dumps(data, ensure_ascii=False, default=str),
        metadata=data,
    )
