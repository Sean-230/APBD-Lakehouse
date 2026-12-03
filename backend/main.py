import logging
import os
import threading
import zipfile
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

import anyio
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import blob_sync
from chatbot import QuotaError, chat_with_lakehouse
from glossary import (
    delete_relation,
    delete_term,
    draft_glossary_from_text,
    load_glossary,
    reset_glossary,
    update_glossary_settings,
    upsert_relation,
    upsert_term,
)
from vector_store import (
    clear_all_vectors,
    get_vector_stats,
    index_table_to_vectors,
    rebuild_all_vectors,
    remove_table_vectors,
    search_vectors,
)
from lakehouse import (
    StaleTableError,
    create_table_row,
    delete_table_row,
    drop_iceberg_table,
    get_catalog_summary,
    get_overview_data,
    get_table_rows,
    ingest_uploaded_file,
    ingest_web_url,
    promote_bronze_to_silver,
    promote_silver_to_gold,
    read_ingest_logs,
    rebuild_gold,
    reset_warehouse,
    run_duckdb_sql,
    save_sql_as_gold,
    update_table_row,
)

app = FastAPI(title="SuraLake API — APBD Surabaya Apache Iceberg Lakehouse")

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # keep in step with next.config.ts
CHAT_PER_MINUTE = 15
CHAT_PER_MINUTE_ALL = 60  # all clients together; the per-client address can be faked
log = logging.getLogger("suralake")


@app.middleware("http")
async def block_cross_site_writes(request: Request, call_next):
    # Browsers set this header themselves; another website cannot fake it.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("sec-fetch-site") == "cross-site":
        return JSONResponse({"detail": "Permintaan dari situs lain ditolak."}, status_code=403)
    if request.method == "GET" and request.url.path.startswith("/api/") and request.url.path != "/api/health":
        await anyio.to_thread.run_sync(blob_sync.pull_if_newer)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


_cors_origins = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class WebIngestRequest(BaseModel):
    url: str


class BlobIngestRequest(BaseModel):
    pathname: str
    filename: str | None = None


class SqlRequest(BaseModel):
    query: str


@app.get("/api/health")
def health():
    return {"status": "ok", "engine": "PyIceberg + DuckDB"}


@app.get("/api/overview")
def overview():
    return get_overview_data()


@app.get("/api/catalog")
def catalog():
    return get_catalog_summary()


@app.get("/api/ingest/logs")
def ingest_logs():
    return {"logs": read_ingest_logs()}


@app.post("/api/ingest/file")
def ingest_file(file: UploadFile = File(...)):  # plain def: runs in a thread, server stays responsive
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="File kosong.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Ukuran berkas melebihi 50 MB.")
    try:
        return ingest_uploaded_file(file.filename or "upload.bin", content)
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=400, detail=f"Gagal memproses file: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gagal memproses file: {exc}") from exc


@app.post("/api/ingest/blob")
def ingest_blob(req: BlobIngestRequest):
    try:
        content = blob_sync.download_temp_blob(req.pathname)
        if not content:
            raise HTTPException(status_code=400, detail="File kosong.")
        if len(content) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Ukuran berkas melebihi 50 MB.")
        return ingest_uploaded_file(req.filename or Path(req.pathname).name, content)
    except HTTPException:
        raise
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(status_code=400, detail=f"Gagal memproses file: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gagal memproses file: {exc}") from exc
    finally:
        blob_sync.delete_temp_blob(req.pathname)


@app.post("/api/ingest/web")
def ingest_web(req: WebIngestRequest):
    if not req.url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="URL harus diawali http:// atau https://")
    try:
        return ingest_web_url(req.url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Gagal mengambil URL: {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gagal mengambil URL: {exc}") from exc


@app.post("/api/sql")
def execute_sql(req: SqlRequest):
    blob_sync.pull_if_newer()
    try:
        return run_duckdb_sql(req.query)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/reset")
def reset():
    return reset_warehouse()


class RowPayload(BaseModel):
    data: dict[str, Any]


class PromoteRequest(BaseModel):
    source_table: str
    target_table: str | None = None


@app.get("/api/tables/{namespace}/{table}/rows")
def list_rows(
    namespace: str,
    table: str,
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    search: str = Query(""),
):
    try:
        return get_table_rows(namespace, table, limit=limit, offset=offset, search=search)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/tables/{namespace}/{table}/rows")
def add_row(namespace: str, table: str, payload: RowPayload):
    try:
        return create_table_row(namespace, table, payload.data)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/tables/{namespace}/{table}/rows/{row_idx}")
def edit_row(namespace: str, table: str, row_idx: int, payload: RowPayload, snapshot_id: str = Query(...)):
    try:
        return update_table_row(namespace, table, row_idx, payload.data, snapshot_id)
    except StaleTableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/tables/{namespace}/{table}/rows/{row_idx}")
def remove_row(namespace: str, table: str, row_idx: int, snapshot_id: str = Query(...)):
    try:
        return delete_table_row(namespace, table, row_idx, snapshot_id)
    except StaleTableError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/tables/{namespace}/{table}")
def remove_table(namespace: str, table: str):
    try:
        return drop_iceberg_table(namespace, table)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/transform/silver")
def transform_silver(req: PromoteRequest):
    try:
        return promote_bronze_to_silver(req.source_table, req.target_table)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/transform/gold")
def transform_gold():
    try:
        return rebuild_gold()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/transform/gold/promote")
def transform_silver_to_gold(req: PromoteRequest):
    try:
        return promote_silver_to_gold(req.source_table, req.target_table)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class SaveGoldRequest(BaseModel):
    query: str
    table_name: str


@app.post("/api/sql/save-gold")
def sql_save_gold(req: SaveGoldRequest):
    try:
        return save_sql_as_gold(req.query, req.table_name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ChatHistoryItem(BaseModel):
    role: str
    content: str = Field(max_length=20000)


class ChatRequest(BaseModel):
    message: str = Field(max_length=2000)
    history: list[ChatHistoryItem] = Field(default=[], max_length=20)


# shortcut: per-process memory; move to a shared store if the backend ever runs several workers.
_chat_hits: defaultdict[str, deque[float]] = defaultdict(deque)
_chat_lock = threading.Lock()


def _check_chat_rate(request: Request) -> None:
    # The Next.js proxy appends the real client address as the last X-Forwarded-For entry.
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    client = forwarded or (request.client.host if request.client else "unknown")
    now = time.monotonic()
    with _chat_lock:
        for key in [k for k, v in _chat_hits.items() if v and now - v[-1] > 60]:
            del _chat_hits[key]
        for key, limit in ((client, CHAT_PER_MINUTE), ("*all*", CHAT_PER_MINUTE_ALL)):
            hits = _chat_hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= limit:
                raise HTTPException(status_code=429, detail="Terlalu banyak pertanyaan. Coba lagi dalam satu menit.")
        _chat_hits[client].append(now)
        _chat_hits["*all*"].append(now)


@app.post("/api/chat")
def chat_endpoint(req: ChatRequest, request: Request):
    _check_chat_rate(request)
    blob_sync.pull_if_newer()
    try:
        return chat_with_lakehouse(
            req.message, [{"role": h.role, "content": h.content} for h in req.history]
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except QuotaError as exc:
        log.warning("%s", exc)
        raise HTTPException(
            status_code=429, detail="Kuota asisten AI sedang penuh. Coba lagi sekitar satu menit lagi."
        ) from exc
    except Exception as exc:
        log.exception("chat failed")
        raise HTTPException(
            status_code=500, detail="Asisten AI sedang bermasalah. Silakan coba lagi sebentar."
        ) from exc


class VectorIndexRequest(BaseModel):
    table_name: str | None = None


class VectorSearchRequest(BaseModel):
    query: str = Field(max_length=2000)
    top_k: int = Field(default=6, ge=1, le=20)


@app.get("/api/vectors/stats")
def vector_stats():
    return get_vector_stats()


@app.post("/api/vectors/index")
def vector_index(req: VectorIndexRequest):
    try:
        if req.table_name:
            return index_table_to_vectors(req.table_name)
        return rebuild_all_vectors()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/vectors/search")
def vector_search(req: VectorSearchRequest):
    blob_sync.pull_if_newer()
    try:
        return search_vectors(req.query, top_k=req.top_k)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/vectors")
def vector_clear_all():
    try:
        return clear_all_vectors()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/vectors/{table_name:path}")
def vector_delete_table(table_name: str):
    clean = table_name.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Nama tabel tidak boleh kosong.")
    try:
        removed = remove_table_vectors(clean)
        return {"status": "deleted", "table": clean, "vectorsRemoved": removed}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class GlossaryRelationRequest(BaseModel):
    id: str | None = None
    leftTable: str
    leftColumn: str = ""
    rightTable: str
    rightColumn: str = ""
    relationType: str = "compare_only"
    note: str = Field(default="", max_length=2000)


class GlossaryTermRequest(BaseModel):
    id: str | None = None
    term: str = Field(max_length=200)
    table: str = ""
    column: str = ""
    definition: str = Field(max_length=2000)
    doNotConfuseWith: str = Field(default="", max_length=1000)


class GlossarySettingsRequest(BaseModel):
    strictJoinGuard: bool


class GlossaryDraftRequest(BaseModel):
    instruction: str = Field(max_length=1500)


@app.get("/api/glossary")
def glossary_get():
    return load_glossary()


@app.post("/api/glossary/relations")
def glossary_save_relation(req: GlossaryRelationRequest):
    try:
        return upsert_relation(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/glossary/relations/{rel_id}")
def glossary_remove_relation(rel_id: str):
    try:
        return delete_relation(rel_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/glossary/terms")
def glossary_save_term(req: GlossaryTermRequest):
    try:
        return upsert_term(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/glossary/terms/{term_id}")
def glossary_remove_term(term_id: str):
    try:
        return delete_term(term_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.put("/api/glossary/settings")
def glossary_update_settings(req: GlossarySettingsRequest):
    return update_glossary_settings(req.strictJoinGuard)


@app.post("/api/glossary/draft")
def glossary_draft(req: GlossaryDraftRequest):
    try:
        return draft_glossary_from_text(req.instruction)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except QuotaError as exc:
        raise HTTPException(
            status_code=429, detail="Kuota AI sedang penuh. Coba lagi sebentar atau isi form manual."
        ) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gagal membuat draft glossary: {exc}") from exc


@app.post("/api/glossary/reset")
def glossary_reset():
    return reset_glossary()
