import os
import sqlite3
import uuid
import tempfile
import pickle
import hashlib
import threading
import numpy as np
import faiss
import re
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, HTTPException, Path,BackgroundTasks
from typing import Optional
from pydantic import BaseModel
from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document
from langchain_community.embeddings.fastembed import FastEmbedEmbeddings
from langchain_core.prompts import ChatPromptTemplate
from langchain_chroma import Chroma
from langchain_ollama import ChatOllama
from flashrank import Ranker, RerankRequest
import docx as python_docx
import shutil


# SECTION 1: DATABASE SETUP

DB_FILE  = "document_store.db"
db_lock  = threading.Lock()
conn     = sqlite3.connect(DB_FILE, check_same_thread=False)
_cur     = conn.cursor()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS documents_registry (
        doc_id       TEXT PRIMARY KEY,
        filename     TEXT,
        file_format  TEXT,
        total_pages  INTEGER,
        upload_time  DATETIME DEFAULT CURRENT_TIMESTAMP,
        file_hash    TEXT,
        text_hash    TEXT,
        word_set     TEXT
    )
""")
conn.commit()

# Safe migrations for existing DBs
_cols = [r[1] for r in _cur.execute("PRAGMA table_info(documents_registry)").fetchall()]
for _col in ["file_hash", "text_hash", "word_set", "file_format"]:
    if _col not in _cols:
        _cur.execute(f"ALTER TABLE documents_registry ADD COLUMN {_col} TEXT")
        conn.commit()

# Backfill file_format for pre-existing records
_cur.execute("""
    UPDATE documents_registry
    SET file_format = CASE
        WHEN lower(filename) LIKE '%.pdf'  THEN 'pdf'
        WHEN lower(filename) LIKE '%.docx' THEN 'docx'
        ELSE 'unknown'
    END
    WHERE file_format IS NULL
""")
conn.commit()

_cur.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS idx_file_hash
    ON documents_registry(file_hash) WHERE file_hash IS NOT NULL
""")
_cur.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS idx_text_hash
    ON documents_registry(text_hash) WHERE text_hash IS NOT NULL
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS parent_pages (
        id           TEXT PRIMARY KEY,
        text_content TEXT
    )
""")
conn.commit()

# Backfill word_set for records uploaded before this column existed
_stale = _cur.execute(
    "SELECT doc_id FROM documents_registry WHERE word_set IS NULL"
).fetchall()
if _stale:
    print(f"Backfilling word_set for {len(_stale)} document(s)...")
    for (did,) in _stale:
        rows = _cur.execute(
            "SELECT text_content FROM parent_pages WHERE id LIKE ?", (f"{did}_%",)
        ).fetchall()
        if rows:
            txt  = " ".join(r[0] for r in rows if r[0])
            wset = ",".join(sorted(set(re.findall(r'[a-z]{3,}', txt.lower()))))
            _cur.execute(
                "UPDATE documents_registry SET word_set=? WHERE doc_id=?", (wset, did)
            )
    conn.commit()
    print("  Backfill complete.")

_cur.close()


# DB helpers (all writes protected by db_lock)

def db_fetchone(sql, params=()):
    with db_lock:
        c = conn.cursor()
        c.execute(sql, params)
        return c.fetchone()

def db_fetchall(sql, params=()):
    with db_lock:
        c = conn.cursor()
        c.execute(sql, params)
        return c.fetchall()

def db_execute(sql, params=()):
    with db_lock:
        c = conn.cursor()
        c.execute(sql, params)
        conn.commit()

def db_executemany(sql, records):
    with db_lock:
        c = conn.cursor()
        c.executemany(sql, records)
        conn.commit()


# SECTION 2: AI ENGINES

print("Loading FastEmbed (BAAI/bge-small-en-v1.5)...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank reranker...")
ranker = Ranker()

print("Connecting to Phi-3.5 via Ollama...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=3)

CHROMA_DIR  = "chroma_db"
chroma_pdf  = Chroma(persist_directory=CHROMA_DIR, collection_name="pdf_docs",  embedding_function=embedder)
chroma_docx = Chroma(persist_directory=CHROMA_DIR, collection_name="docx_docs", embedding_function=embedder)

def get_chroma(fmt: str) -> Chroma:
    return chroma_pdf if fmt == "pdf" else chroma_docx


FAISS_DIM        = 384
FAISS_INDEX_FILE = "faiss_cache.index"
FAISS_TEXTS_FILE = "cache_texts.pkl"
cache_lock       = threading.Lock()

if os.path.exists(FAISS_INDEX_FILE) and os.path.exists(FAISS_TEXTS_FILE):
    print("Loading FAISS semantic cache...")
    faiss_index = faiss.read_index(FAISS_INDEX_FILE)
    with open(FAISS_TEXTS_FILE, "rb") as f:
        cache_texts = pickle.load(f)
    print(f"  {faiss_index.ntotal} cached answers loaded.")
else:
    faiss_index = faiss.IndexFlatL2(FAISS_DIM)
    cache_texts = {}


# SECTION 3: UTILITIES

def compute_file_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()

def extract_clean_words(pages) -> set:
    combined = " ".join(p.page_content for p in pages if p.page_content)
    return set(re.findall(r'[a-z]{3,}', combined.lower()))

def compute_text_hash(word_set: set) -> str:
    return hashlib.sha256(" ".join(sorted(word_set)).encode()).hexdigest()

def jaccard_similarity(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)

def load_docx_pages(path: str) -> list:
    doc        = python_docx.Document(path)
    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(c.text.strip() for c in row.cells if c.text.strip())
            if row_text:
                paragraphs.append(row_text)

    if not paragraphs:
        return []

    pages = []
    for i in range(0, len(paragraphs), 50):
        chunk = "\n".join(paragraphs[i:i + 50])
        if chunk.strip():
            pages.append(Document(page_content=chunk))
    return pages


def _normalize_rerank_result(result) -> dict:
    """
    FlashRank rerank() output shape varies across versions.
    Normalise to a plain dict with keys: text, score, meta.
    """
    if isinstance(result, dict):
        return result
    return {
        "text":  getattr(result, "text",  ""),
        "score": getattr(result, "score", 0.0),
        "meta":  getattr(result, "meta",  getattr(result, "metadata", {})),
    }


def _delete_document(doc_id: str, fmt: str):
    """Delete doc from SQLite and ChromaDB. Clears semantic cache to prevent stale answers."""
    db_execute("DELETE FROM documents_registry WHERE doc_id=?", (doc_id,))
    db_execute("DELETE FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",))

    # FIX: Chroma.delete() takes ids=, not where=
    chroma = get_chroma(fmt)
    try:
        existing_ids = chroma.get(where={"doc_id": doc_id})["ids"]
        if existing_ids:
            chroma.delete(ids=existing_ids)
    except Exception as e:
        print(f"Warning: ChromaDB delete for doc_id={doc_id} encountered: {e}")

    # FIX: invalidate semantic cache so stale answers are not served
    _clear_cache_internal()


def _clear_cache_internal():
    global faiss_index, cache_texts
    with cache_lock:
        faiss_index = faiss.IndexFlatL2(FAISS_DIM)
        cache_texts = {}


# SECTION 4: APP

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    with cache_lock:
        faiss.write_index(faiss_index, FAISS_INDEX_FILE)
        with open(FAISS_TEXTS_FILE, "wb") as f:
            pickle.dump(cache_texts, f)
    conn.commit()
    conn.close()


app = FastAPI(
    title="OmniDoc-AI",
    version="1.0",
    description=f"""
A local RAG engine for intelligent document querying.

**Supported formats:** PDF · DOCX

**How it works:**
- Documents are chunked, embedded via `BAAI/bge-small-en-v1.5`, and stored in ChromaDB.
- Queries hit a FAISS semantic cache first. On a miss, top chunks are retrieved, reranked by FlashRank,
  and passed to **{llm.model}** with smart context windowing.
- PDF and DOCX live in separate vector collections — no cross-format conflicts.

**Smart ingestion:**
Uploading a file that already exists (by bytes, content, or rename) is blocked.
Uploading an updated version of an existing file (same format, similar content) auto-replaces the old one.
""",
    lifespan=lifespan,
)

# SECTION 5: HEALTH

@app.get(
    "/health",
    summary="Engine Status",
    tags=["System"],
)
async def health_check():
    return {
        "engines": {
            "BAAI/bge-small-en-v1.5": "ok",
            "FlashRank": "ok",
            "LLM (phi3.5)": "ok",
            "Database (ChromaDB)": "ok",
        }
    }

# SECTION 6: UPLOAD

EXACT_THRESHOLD  = 0.97
UPDATE_THRESHOLD = 0.50

JOB_STORE = {}

def _cleanup_job(job_id: str, delay: int = 300):
    """5 minute (300 sec) baad memory se job entry clear karega"""
    time.sleep(delay)
    JOB_STORE.pop(job_id, None)

# --- NAYA BACKGROUND FUNCTION ---
def process_document_bg(job_id: str, tmp_path: str, filename: str, fmt: str):
    try:
        doc_id = str(uuid.uuid4())
        JOB_STORE[job_id]["message"] = "Analyzing file hash..."

        # 1. Byte-exact check
        fhash    = compute_file_hash(tmp_path)
        existing = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash=?", (fhash,)
        )
        if existing:
            JOB_STORE[job_id] = {"status": "failed", "message": f"File already exists as '{existing[1]}' (id: {existing[0]})."}
            return

        # 2. Load pages
        JOB_STORE[job_id]["message"] = "Extracting text & pages..."
        pages = PyPDFLoader(tmp_path).load() if fmt == "pdf" else load_docx_pages(tmp_path)
        if not pages:
            JOB_STORE[job_id] = {"status": "failed", "message": "Document has no readable text."}
            return

        # 3. Content checks
        JOB_STORE[job_id]["message"] = "Checking for semantic duplicates..."
        words     = extract_clean_words(pages)
        text_hash = compute_text_hash(words)

        dup = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE text_hash=? AND file_format=?",
            (text_hash, fmt),
        )
        if dup:
            JOB_STORE[job_id] = {"status": "failed", "message": f"Identical {fmt.upper()} already exists as '{dup[1]}' (id: {dup[0]})."}
            return

        best_id, best_name, best_sim = None, None, 0.0
        for eid, ename, ewset in db_fetchall(
            "SELECT doc_id, filename, word_set FROM documents_registry WHERE file_format=?", (fmt,)
        ):
            if not ewset:
                continue
            sim = jaccard_similarity(words, set(ewset.split(",")))
            if sim >= EXACT_THRESHOLD:
                JOB_STORE[job_id] = {"status": "failed", "message": f"{fmt.upper()} content is {sim*100:.1f}% identical to '{ename}'. Possibly renamed."}
                return
            if sim > best_sim:
                best_id, best_name, best_sim = eid, ename, sim

        replaced_id   = best_id   if best_sim >= UPDATE_THRESHOLD else None
        replaced_name = best_name if best_sim >= UPDATE_THRESHOLD else None

        # 4. Chunking & Vectorizing
        JOB_STORE[job_id]["message"] = "Chunking and creating vector embeddings (This takes time)..."
        splitter       = RecursiveCharacterTextSplitter(chunk_size=400, chunk_overlap=50)
        parent_records = []
        child_chunks   = []

        for i, page in enumerate(pages):
            text = page.page_content.strip()
            if not text:
                continue
            pid = f"{doc_id}_page_{i}"
            parent_records.append((pid, text))
            for child in splitter.create_documents([text]):
                child.metadata = {
                    "parent_id":   pid,
                    "doc_id":      doc_id,
                    "doc_name":    filename,
                    "file_format": fmt,
                }
                child_chunks.append(child)

        # 5. Atomic DB updates
        JOB_STORE[job_id]["message"] = "Saving to isolated Vector Database..."
        if replaced_id:
            _delete_document(replaced_id, fmt)

        db_execute(
            "INSERT INTO documents_registry "
            "(doc_id, filename, file_format, total_pages, file_hash, text_hash, word_set) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (doc_id, filename, fmt, len(pages), fhash, text_hash, ",".join(sorted(words))),
        )
        if parent_records:
            db_executemany("INSERT INTO parent_pages (id, text_content) VALUES (?, ?)", parent_records)
        if child_chunks:
            get_chroma(fmt).add_documents(child_chunks)

        msg = (
            f"Updated {fmt.upper()} detected ({best_sim*100:.1f}% overlap). '{replaced_name}' replaced."
            if replaced_id
            else f"{fmt.upper()} indexed successfully."
        )

        JOB_STORE[job_id] = {"status": "done", "message": msg}
        threading.Thread(target=_cleanup_job, args=(job_id,), daemon=True).start()

    except Exception as e:
        JOB_STORE[job_id] = {"status": "failed", "message": f"Processing error: {e}"}
        threading.Thread(target=_cleanup_job, args=(job_id,), daemon=True).start()
    finally:
        # Pura hone ke baad temp file safely delete kar do
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception as e:
            print(f"Warning: Temp file delete nahi ho payi: {e}")


# --- NAYA UPLOAD ENDPOINT (Purana wala ud gaya) ---
@app.post(
    "/upload",
    summary="Upload a Document (Async)",
    tags=["Ingestion"]
)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(..., description="PDF or DOCX file.")
):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx"]:
        raise HTTPException(400, "Only PDF and DOCX files are accepted.")

    fmt = ext.lstrip(".")
    job_id = str(uuid.uuid4())

    # Pehle file ko securely save karo taaki background task use padh sake
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=ext)
        os.close(fd)
        with open(tmp_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        raise HTTPException(500, f"Failed to save uploaded file: {e}")

    # Job initialize karo
    JOB_STORE[job_id] = {"status": "processing", "message": "File received. Waiting in queue..."}

    # Background task me bhejo
    background_tasks.add_task(process_document_bg, job_id, tmp_path, file.filename, fmt)

    return {"job_id": job_id, "status": "processing", "message": "File uploaded successfully."}


# --- POLLING KE LIYE NAYA ENDPOINT ---
@app.get("/upload/status/{job_id}", tags=["Ingestion"])
async def get_upload_status(job_id: str):
    if job_id not in JOB_STORE:
        raise HTTPException(404, "Job not found")
    return JOB_STORE[job_id]


# SECTION 7: QUERY

rag_prompt = ChatPromptTemplate.from_template("""
You are an expert technical assistant. Answer using ONLY the context below. Do not hallucinate.
If the context contains lists or bullet points relevant to the question, include them verbatim.
If the answer is not in the context, say so.

CONTEXT:
{context}

QUESTION:
{question}

ANSWER:
""")


class QueryRequest(BaseModel):
    question: str
    doc_id:   Optional[str] = None

    model_config = {
        "json_schema_extra": {
            "example": {
                "question": "",
                "doc_id":   "",
            }
        }
    }


@app.post(
    "/query",
    summary="Query Documents",
    description="""
Ask a question against all indexed documents.

Provide `doc_id` to restrict search to a single document — omit it to search across everything.

**Pipeline:** FAISS semantic cache → ChromaDB retrieval (PDF + DOCX) → FlashRank reranking → smart context windowing → Phi-3.5 generation.
""",
    tags=["Query"],
)
async def query_documents(req: QueryRequest):
    try:
        q_vec = np.array([embedder.embed_query(req.question)], dtype=np.float32)

        # Fast path: semantic cache
        with cache_lock:
            index_total = faiss_index.ntotal

        if index_total > 0:
            with cache_lock:
                dists, idxs = faiss_index.search(q_vec, k=1)

            if dists[0][0] < 0.15:
                cache_key = int(idxs[0][0])
                # FIX: guard against index/dict desync
                with cache_lock:
                    cached_result = cache_texts.get(cache_key)

                if cached_result is not None:
                    if isinstance(cached_result, dict):
                        result_copy = cached_result.copy()
                        if "LLM" in result_copy:
                            result_copy["LLM"] = f"semantic_cache ({result_copy['LLM']})"
                        return result_copy
                    return {
                        "answer":  cached_result,
                        "LLM":     "semantic_cache",
                        "sources": [],
                    }

        # Retrieval
        if req.doc_id and req.doc_id.strip():
            row = db_fetchone(
                "SELECT file_format FROM documents_registry WHERE doc_id=?", (req.doc_id,)
            )
            if not row:
                raise HTTPException(404, f"Document '{req.doc_id}' not found.")
            target_fmt = row[0] or "pdf"
            chunks = get_chroma(target_fmt).similarity_search(
                req.question, k=16, filter={"doc_id": req.doc_id}
            )
        else:
            chunks = (
                chroma_pdf.similarity_search(req.question,  k=8)
                + chroma_docx.similarity_search(req.question, k=8)
            )

        if not chunks:
            return {"answer": "No relevant content found.", "source": "none"}

        # Rerank
        raw_reranked = ranker.rerank(RerankRequest(
            query=req.question,
            passages=[
                {"id": str(i), "text": c.page_content, "meta": c.metadata}
                for i, c in enumerate(chunks)
            ],
        ))[:3]

        # FIX: normalise FlashRank output regardless of version
        reranked = [_normalize_rerank_result(r) for r in raw_reranked]

        # Build smart context window
        context = ""
        for chunk in reranked:
            meta = chunk.get("meta", {})
            parent_id = meta.get("parent_id", "")
            row = db_fetchone("SELECT text_content FROM parent_pages WHERE id=?", (parent_id,))
            if row:
                parent = row[0]
                snippet = chunk.get("text", "")[:80]
                pos     = parent.find(snippet)
                if pos != -1:
                    context += (
                        f"\n\n[{parent_id}]\n"
                        f"{parent[max(0, pos - 300): pos + len(chunk.get('text', '')) + 300]}"
                    )
                else:
                    context += f"\n\n[{parent_id}]\n{chunk.get('text', '')}"

        answer = await (rag_prompt | llm).ainvoke(
            {"context": context, "question": req.question}
        )

        # Group sources
        docs_map = {}
        for chunk in reranked:
            meta     = chunk.get("meta", {})
            pid      = meta.get("parent_id", "")
            did      = meta.get("doc_id", "")
            filename = meta.get("doc_name", "")

            page_str = pid.split("_page_")[-1]
            page_num = str(int(page_str) + 1) if page_str.isdigit() else "Unknown"

            if did not in docs_map:
                docs_map[did] = {"filename": filename, "doc_id": did, "pages": set()}
            docs_map[did]["pages"].add(page_num)

        source_details = []
        for d in docs_map.values():
            sorted_pages = sorted(
                list(d["pages"]), key=lambda x: int(x) if x.isdigit() else x
            )
            source_details.append({
                "filename": d["filename"],
                "doc_id":   d["doc_id"],
                "page":     ", ".join(sorted_pages),
            })

        response_data = {
            "answer":  answer.content,
            "LLM":     getattr(llm, "model", "unknown_model"),
            "sources": source_details,
        }

        with cache_lock:
            next_idx = faiss_index.ntotal
            cache_texts[next_idx] = response_data
            faiss_index.add(q_vec)

        return response_data

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Query failed: {e}")

# SECTION 8: DOCUMENT MANAGEMENT

@app.get(
    "/documents",
    summary="List Documents",
    description="Returns all indexed documents with chunk counts per document.",
    tags=["Management"],
)
async def list_documents():
    try:
        rows = db_fetchall(
            "SELECT doc_id, filename, file_format, total_pages, upload_time "
            "FROM documents_registry ORDER BY upload_time DESC"
        )
        docs = []
        for doc_id, filename, fmt, pages, uploaded_at in rows:
            fmt = fmt or "pdf"
            try:
                chunks = len(get_chroma(fmt).get(where={"doc_id": doc_id})["ids"])
            except Exception:
                chunks = -1
            docs.append({
                "document_id": doc_id,
                "filename":    filename,
                "format":      fmt,
                "total_pages": pages,
                "chunks":      chunks,
                "uploaded_at": uploaded_at,
            })
        return {"total": len(docs), "documents": docs}
    except Exception as e:
        raise HTTPException(500, f"Database error: {e}")


@app.delete(
    "/documents/{doc_id}",
    summary="Delete a Document",
    description="Permanently removes a document, its parent pages, and all vector embeddings.",
    tags=["Management"],
)
async def delete_document(
    doc_id: str = Path(..., description="Document ID to delete."),
):
    try:
        row = db_fetchone(
            "SELECT filename, file_format FROM documents_registry WHERE doc_id=?", (doc_id,)
        )
        if not row:
            raise HTTPException(404, f"Document '{doc_id}' not found.")
        _delete_document(doc_id, row[1] or "pdf")
        return {"message": f"'{row[0]}' deleted.", "document_id": doc_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Deletion failed: {e}")


# SECTION 9: CACHE

@app.delete(
    "/cache",
    summary="Clear Semantic Cache",
    description="Resets the FAISS semantic cache. Run this after bulk document updates to ensure fresh results.",
    tags=["System"],
)
async def clear_cache():
    _clear_cache_internal()
    return {"message": "Cache cleared.", "entries": 0}