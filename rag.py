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
import json
import csv
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, HTTPException, Path, BackgroundTasks, Header
from typing import Optional, List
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


DB_FILE = "document_store.db"
db_lock = threading.Lock()
conn    = sqlite3.connect(DB_FILE, check_same_thread=False)
_cur    = conn.cursor()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS documents_registry (
        doc_id         TEXT PRIMARY KEY,
        filename       TEXT,
        file_format    TEXT,
        source_type    TEXT DEFAULT 'document',
        total_pages    INTEGER,
        upload_time    DATETIME DEFAULT CURRENT_TIMESTAMP,
        file_hash      TEXT,
        text_hash      TEXT,
        word_set       TEXT,
        access_roles   TEXT DEFAULT 'employee,manager,analyst,compliance,admin',
        sensitivity    TEXT DEFAULT 'general'
    )
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id    TEXT PRIMARY KEY,
        username   TEXT UNIQUE,
        role       TEXT,
        department TEXT,
        api_key    TEXT UNIQUE
    )
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS query_audit (
        audit_id      TEXT PRIMARY KEY,
        user_id       TEXT,
        username      TEXT,
        role          TEXT,
        question      TEXT,
        answer_summary TEXT,
        sources_used  TEXT,
        timestamp     DATETIME DEFAULT CURRENT_TIMESTAMP,
        access_denied INTEGER DEFAULT 0
    )
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS parent_pages (
        id           TEXT PRIMARY KEY,
        text_content TEXT
    )
""")
conn.commit()

_cols = [r[1] for r in _cur.execute("PRAGMA table_info(documents_registry)").fetchall()]
for _col in ["file_hash", "text_hash", "word_set", "file_format", "source_type", "access_roles", "sensitivity"]:
    if _col not in _cols:
        _cur.execute(f"ALTER TABLE documents_registry ADD COLUMN {_col} TEXT")
        conn.commit()

_cur.execute("""
    UPDATE documents_registry
    SET file_format = CASE
        WHEN lower(filename) LIKE '%.pdf'  THEN 'pdf'
        WHEN lower(filename) LIKE '%.docx' THEN 'docx'
        WHEN lower(filename) LIKE '%.csv'  THEN 'csv'
        WHEN lower(filename) LIKE '%.json' THEN 'json'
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
                "UPDATE documents_registry SET word_set=? WHERE doc_id=?", (wset, did))
    conn.commit()

_seed_users = _cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
if _seed_users == 0:
    demo_users_raw = [
        ("u001", "alice",   "admin",      "IT",         "key-alice-admin-001"),
        ("u002", "bob",     "manager",    "Operations", "key-bob-manager-002"),
        ("u003", "carol",   "analyst",    "Finance",    "key-carol-analyst-003"),
        ("u004", "dave",    "employee",   "HR",         "key-dave-employee-004"),
        ("u005", "eve",     "compliance", "Legal",      "key-eve-compliance-005"),]
    demo_users = [
        (uid, uname, role, dept, hashlib.sha256(key.encode()).hexdigest()) 
        for uid, uname, role, dept, key in demo_users_raw
            ]
    _cur.executemany(
        "INSERT INTO users (user_id, username, role, department, api_key) VALUES (?,?,?,?,?)",
        demo_users
    )
    conn.commit()
    print("Demo users seeded.")

_cur.close()


ROLE_PERMISSIONS = {
    "admin":      ["general", "confidential", "restricted", "compliance", "audit"],
    "compliance": ["general", "confidential", "compliance", "audit"],
    "manager":    ["general", "confidential"],
    "analyst":    ["general", "confidential"],
    "employee":   ["general"],}

SENSITIVE_KEYWORDS = [
    "salary", "payroll", "termination", "legal dispute", "lawsuit",
    "password", "credentials", "pii", "ssn", "classified",
    "acquisition", "merger", "layoff", "insider"]

SOURCE_TYPE_ROLES = {
    "document":  ["employee", "analyst", "manager", "compliance", "admin"],
    "csv":       ["analyst", "manager", "compliance", "admin"],
    "json_log":  ["manager", "compliance", "admin"],
    "audit":     ["compliance", "admin"],
    "report":    ["analyst", "manager", "compliance", "admin"],}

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

def get_user_from_key(api_key: str):
    if not api_key:
        return None
    hashed_key = hashlib.sha256(api_key.encode()).hexdigest()
    row = db_fetchone(
        "SELECT user_id, username, role, department FROM users WHERE api_key=?", (hashed_key,))
    if not row:
        return None
    return {"user_id": row[0], "username": row[1], "role": row[2], "department": row[3]}

def check_document_access(user: dict, doc_sensitivity: str, doc_source_type: str) -> bool:
    role = user.get("role", "employee")
    allowed_sensitivity = ROLE_PERMISSIONS.get(role, ["general"])
    if doc_sensitivity not in allowed_sensitivity:
        return False
    allowed_source_roles = SOURCE_TYPE_ROLES.get(doc_source_type, ["employee", "analyst", "manager", "compliance", "admin"])
    return role in allowed_source_roles

def is_sensitive_query(question: str) -> bool:
    q_lower = question.lower()
    return any(kw in q_lower for kw in SENSITIVE_KEYWORDS)

def log_audit(user: dict, question: str, answer_summary: str, sources: list, access_denied: bool = False):
    try:
        db_execute(
            "INSERT INTO query_audit (audit_id, user_id, username, role, question, answer_summary, sources_used, access_denied) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                str(uuid.uuid4()),
                user.get("user_id", "unknown"),
                user.get("username", "unknown"),
                user.get("role", "unknown"),
                question,
                answer_summary[:200] if answer_summary else "",
                json.dumps(sources),
                1 if access_denied else 0
            )
        )
    except Exception as e:
        print(f"Audit log failed: {e}")


print("Loading FastEmbed (BAAI/bge-small-en-v1.5)...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank reranker...")
ranker = Ranker()

print("Connecting to Phi-3.5 via Ollama...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=3)

CHROMA_DIR      = "chroma_db"
chroma_pdf      = Chroma(persist_directory=CHROMA_DIR, collection_name="pdf_docs",    embedding_function=embedder)
chroma_docx     = Chroma(persist_directory=CHROMA_DIR, collection_name="docx_docs",   embedding_function=embedder)
chroma_csv      = Chroma(persist_directory=CHROMA_DIR, collection_name="csv_data",    embedding_function=embedder)
chroma_json     = Chroma(persist_directory=CHROMA_DIR, collection_name="json_logs",   embedding_function=embedder)
chroma_report   = Chroma(persist_directory=CHROMA_DIR, collection_name="reports",     embedding_function=embedder)

def get_chroma(fmt: str, source_type: str = "document") -> Chroma:
    if source_type == "csv" or fmt == "csv":
        return chroma_csv
    if source_type in ("json_log", "audit") or fmt == "json":
        return chroma_json
    if source_type == "report":
        return chroma_report
    if fmt == "docx":
        return chroma_docx
    return chroma_pdf


QUERY_ROUTING_KEYWORDS = {
    "json_log":  ["log", "alert", "event", "audit trail", "incident", "error", "warning", "trace"],
    "csv":       ["table", "row", "column", "dataset", "spreadsheet", "numbers", "figures", "data"],
    "audit":     ["compliance", "regulation", "policy violation", "access record", "who accessed"],
    "report":    ["report", "summary", "analysis", "findings", "recommendation", "technical"],
}

def route_query_to_sources(question: str) -> List[str]:
    q_lower = question.lower()
    matched = []
    for source_type, keywords in QUERY_ROUTING_KEYWORDS.items():
        if any(kw in q_lower for kw in keywords):
            matched.append(source_type)
    if not matched:
        matched = ["document", "report"]
    return matched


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

def load_csv_pages(path: str) -> list:
    pages = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        rows   = list(reader)
    if not rows:
        return []
    headers = list(rows[0].keys())
    for i in range(0, len(rows), 30):
        batch = rows[i:i + 30]
        lines = [" | ".join(f"{k}: {v}" for k, v in row.items() if v.strip()) for row in batch]
        text  = f"Columns: {', '.join(headers)}\n" + "\n".join(lines)
        if text.strip():
            pages.append(Document(page_content=text))
    return pages

def load_json_pages(path: str) -> list:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        data = json.load(f)
    pages = []
    if isinstance(data, list):
        for i in range(0, len(data), 20):
            batch = data[i:i + 20]
            text  = json.dumps(batch, indent=2)
            if text.strip():
                pages.append(Document(page_content=text))
    elif isinstance(data, dict):
        pages.append(Document(page_content=json.dumps(data, indent=2)))
    return pages

def _normalize_rerank_result(result) -> dict:
    if isinstance(result, dict):
        return result
    return {
        "text":  getattr(result, "text",  ""),
        "score": getattr(result, "score", 0.0),
        "meta":  getattr(result, "meta",  getattr(result, "metadata", {})),
    }

def compute_confidence(reranked_chunks: list) -> dict:
    if not reranked_chunks:
        return {"score": 0.0, "label": "low", "note": "No relevant chunks found."}
    top_score = reranked_chunks[0].get("score", 0.0)
    num_sources = len(set(
        c.get("meta", {}).get("doc_id", "") for c in reranked_chunks
    ))
    if top_score >= 0.75 and num_sources >= 2:
        label = "high"
    elif top_score >= 0.45:
        label = "medium"
    else:
        label = "low"
    return {
        "score":       round(float(top_score), 3),
        "label":       label,
        "sources_used": num_sources,
        "note": f"Top reranker score {top_score:.2f} across {num_sources} source(s)."
    }

def _delete_document(doc_id: str, fmt: str, source_type: str = "document"):
    db_execute("DELETE FROM documents_registry WHERE doc_id=?", (doc_id,))
    db_execute("DELETE FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",))
    chroma = get_chroma(fmt, source_type)
    try:
        existing_ids = chroma.get(where={"doc_id": doc_id})["ids"]
        if existing_ids:
            chroma.delete(ids=existing_ids)
    except Exception as e:
        print(f"Warning: ChromaDB delete for doc_id={doc_id} encountered: {e}")
    _clear_cache_internal()

def _clear_cache_internal():
    global faiss_index, cache_texts
    with cache_lock:
        faiss_index = faiss.IndexFlatL2(FAISS_DIM)
        cache_texts = {}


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
    title="Enterprise RAG Intelligence",
    version="1.0",
    description="A secure, context-aware enterprise RAG pipeline with strict Role-Based Access Control (RBAC) and multi-source reasoning.",
    lifespan=lifespan,
)


rag_prompt = ChatPromptTemplate.from_template("""
You are a secure enterprise AI assistant. Your job is to answer questions using ONLY the provided context.
Do not guess or hallucinate. If the answer is not in the context, say "The available documents do not contain enough information to answer this question."

If the question involves sensitive topics (HR, legal, financials), be extra careful and stick strictly to what the documents say.
Always include relevant details from the context to support your answer.

CONTEXT (retrieved from enterprise data sources):
{context}

USER QUESTION:
{question}

ANSWER (be factual, grounded, and cite source references by their [parent_id] labels above):
""")


class QueryRequest(BaseModel):
    question: str
    doc_id:   Optional[str] = None

    model_config = {
        "json_schema_extra": {
            "example": {
                "question": "What are the compliance requirements for Q3?",
                "doc_id":   ""}}}


EXACT_THRESHOLD  = 0.97
UPDATE_THRESHOLD = 0.50
JOB_STORE        = {}


def process_document_bg(job_id: str, tmp_path: str, filename: str, fmt: str, source_type: str, sensitivity: str, access_roles: str):
    try:
        doc_id = str(uuid.uuid4())
        JOB_STORE[job_id]["message"] = "Analyzing file hash..."

        fhash    = compute_file_hash(tmp_path)
        existing = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash=?", (fhash,)
        )
        if existing:
            JOB_STORE[job_id] = {"status": "failed", "message": f"File already exists as '{existing[1]}' (id: {existing[0]})."}
            return

        JOB_STORE[job_id]["message"] = "Extracting text and pages..."
        if fmt == "pdf":
            pages = PyPDFLoader(tmp_path).load()
        elif fmt == "docx":
            pages = load_docx_pages(tmp_path)
        elif fmt == "csv":
            pages = load_csv_pages(tmp_path)
        elif fmt == "json":
            pages = load_json_pages(tmp_path)
        else:
            pages = []

        if not pages:
            JOB_STORE[job_id] = {"status": "failed", "message": "Document has no readable text."}
            return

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

        JOB_STORE[job_id]["message"] = "Chunking and creating vector embeddings (this may take a moment)..."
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
                    "source_type": source_type,
                    "sensitivity": sensitivity,
                }
                child_chunks.append(child)

        JOB_STORE[job_id]["message"] = "Saving to vector database..."
        if replaced_id:
            row = db_fetchone("SELECT file_format, source_type FROM documents_registry WHERE doc_id=?", (replaced_id,))
            _delete_document(replaced_id, row[0] if row else fmt, row[1] if row else source_type)

        db_execute(
            "INSERT INTO documents_registry "
            "(doc_id, filename, file_format, source_type, total_pages, file_hash, text_hash, word_set, access_roles, sensitivity) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, filename, fmt, source_type, len(pages), fhash, text_hash, ",".join(sorted(words)), access_roles, sensitivity),
        )
        if parent_records:
            db_executemany("INSERT INTO parent_pages (id, text_content) VALUES (?, ?)", parent_records)
        if child_chunks:
            get_chroma(fmt, source_type).add_documents(child_chunks)

        msg = (
            f"Updated {fmt.upper()} detected ({best_sim*100:.1f}% overlap). '{replaced_name}' replaced by new version."
            if replaced_id
            else f"{fmt.upper()} [{source_type}] indexed successfully with {sensitivity} sensitivity level."
        )
        JOB_STORE[job_id] = {"status": "done", "message": msg, "doc_id": doc_id}
        threading.Timer(300.0, lambda: JOB_STORE.pop(job_id, None)).start()

    except Exception as e:
        JOB_STORE[job_id] = {"status": "failed", "message": f"Processing error: {e}"}
        threading.Timer(300.0, lambda: JOB_STORE.pop(job_id, None)).start()
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception as e:
            print(f"Warning: Could not delete temp file: {e}")


@app.get("/health", summary="Engine Status", tags=["System"])
async def health_check():
    return {
        "status": "ok",
        "engines": {
            "embeddings":  "BAAI/bge-small-en-v1.5 (FastEmbed)",
            "reranker":    "FlashRank",
            "llm":         f"phi3.5 (Ollama)",
            "vector_store": "ChromaDB (5 collections)",
            "cache":       f"FAISS ({faiss_index.ntotal} entries)",
        },
        "collections": ["pdf_docs", "docx_docs", "csv_data", "json_logs", "reports"],
        "rbac": "enabled",
    }


@app.post("/upload", summary="Upload a Document (Async)", tags=["Ingestion"])
async def upload_document(
    background_tasks: BackgroundTasks,
    file:         UploadFile = File(..., description="PDF, DOCX, CSV, or JSON file."),
    source_type:  str = "document",
    sensitivity:  str = "general",
    access_roles: str = "employee,manager,analyst,compliance,admin",
    x_api_key:    Optional[str] = Header(None),
):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required. Pass it as the X-Api-Key header.")
    if user["role"] not in ("admin", "manager", "compliance"):
        raise HTTPException(403, f"Your role '{user['role']}' does not have upload permissions.")

    valid_source_types = list(SOURCE_TYPE_ROLES.keys())
    if source_type not in valid_source_types:
        raise HTTPException(400, f"Invalid source_type. Must be one of: {valid_source_types}")

    valid_sensitivities = list(ROLE_PERMISSIONS.get("admin", []))
    if sensitivity not in valid_sensitivities:
        raise HTTPException(400, f"Invalid sensitivity. Must be one of: {valid_sensitivities}")

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx", ".csv", ".json"]:
        raise HTTPException(400, "Only PDF, DOCX, CSV, and JSON files are accepted.")

    fmt    = ext.lstrip(".")
    job_id = str(uuid.uuid4())

    try:
        fd, tmp_path = tempfile.mkstemp(suffix=ext)
        os.close(fd)
        with open(tmp_path, "wb") as f:
            shutil.copyfileobj(file.file, f)
    except Exception as e:
        raise HTTPException(500, f"Failed to save uploaded file: {e}")

    JOB_STORE[job_id] = {"status": "processing", "message": "File received. Waiting in queue..."}
    background_tasks.add_task(
        process_document_bg, job_id, tmp_path, file.filename, fmt, source_type, sensitivity, access_roles
    )
    return {"job_id": job_id, "status": "processing", "message": "File uploaded. Use /upload/status/{job_id} to track progress."}


@app.get("/upload/status/{job_id}", tags=["Ingestion"])
async def get_upload_status(job_id: str):
    if job_id not in JOB_STORE:
        raise HTTPException(404, "Job not found.")
    return JOB_STORE[job_id]


@app.post("/query", summary="Query Enterprise Data", tags=["Query"])
async def query_documents(
    req:       QueryRequest,
    x_api_key: Optional[str] = Header(None),
):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required. Pass it as the X-Api-Key header.")

    role = user["role"]

    if is_sensitive_query(req.question) and role == "employee":
        log_audit(user, req.question, "BLOCKED: sensitive query", [], access_denied=True)
        raise HTTPException(403, "Your query appears to involve restricted information. Please contact your manager or the compliance team.")

    try:
        q_vec = np.array([embedder.embed_query(req.question)], dtype=np.float32)

        with cache_lock:
            index_total = faiss_index.ntotal

        if index_total > 0:
            with cache_lock:
                dists, idxs = faiss_index.search(q_vec, k=1)
            if dists[0][0] < 0.15:
                cache_key = int(idxs[0][0])
                with cache_lock:
                    cached_result = cache_texts.get(cache_key)
                
                if cached_result is not None:
                    has_cache_access = True
                    if isinstance(cached_result, dict):
                        for src in cached_result.get("sources", []):
                            if not check_document_access(user, src.get("sensitivity", "general"), src.get("source_type", "document")):
                                has_cache_access = False
                                break
                    
                    if has_cache_access:
                        if isinstance(cached_result, dict):
                            result_copy = cached_result.copy()
                            if "llm" in result_copy:
                                result_copy["llm"] = f"semantic_cache ({result_copy['llm']})"
                            result_copy["retrieval_trace"] = {"cache_hit": True}
                            log_audit(user, req.question, result_copy.get("answer", "")[:200], result_copy.get("sources", []))
                            return result_copy
                        log_audit(user, req.question, str(cached_result)[:200], [])
                        return {"answer": cached_result, "llm": "semantic_cache", "sources": [], "retrieval_trace": {"cache_hit": True}}

        if req.doc_id and req.doc_id.strip():
            row = db_fetchone(
                "SELECT file_format, source_type, sensitivity, access_roles FROM documents_registry WHERE doc_id=?",
                (req.doc_id,)
            )
            if not row:
                raise HTTPException(404, f"Document '{req.doc_id}' not found.")
            doc_fmt, doc_source, doc_sens, doc_roles = row[0] or "pdf", row[1] or "document", row[2] or "general", row[3] or ""
            if not check_document_access(user, doc_sens, doc_source):
                log_audit(user, req.question, "BLOCKED: insufficient role", [], access_denied=True)
                raise HTTPException(403, f"You do not have access to this document (sensitivity: {doc_sens}, source: {doc_source}).")
            chunks = get_chroma(doc_fmt, doc_source).similarity_search(
                req.question, k=16, filter={"doc_id": req.doc_id}
            )
            routed_sources = [doc_source]
        else:
            routed_sources = route_query_to_sources(req.question)
            allowed_sensitivity = ROLE_PERMISSIONS.get(role, ["general"])

            chunks = []
            for source_type_key in routed_sources:
                collection_map = {
                    "json_log": chroma_json,
                    "audit":    chroma_json,
                    "csv":      chroma_csv,
                    "report":   chroma_report,
                    "document": chroma_pdf,}
                
                target_chroma = collection_map.get(source_type_key, chroma_pdf)
                candidate     = target_chroma.similarity_search(req.question, k=8)
                for c in candidate:
                    c_sens   = c.metadata.get("sensitivity", "general")
                    c_source = c.metadata.get("source_type", "document")
                    if check_document_access(user, c_sens, c_source):
                        chunks.append(c)

            if not chunks:
                chunks = chroma_pdf.similarity_search(req.question, k=6) + chroma_docx.similarity_search(req.question, k=6)
                chunks = [
                    c for c in chunks
                    if check_document_access(user, c.metadata.get("sensitivity", "general"), c.metadata.get("source_type", "document"))]

        if not chunks:
            log_audit(user, req.question, "No accessible content found.", [])
            return {
                "answer":    "No relevant content found in the documents you have access to.",
                "sources":   [],
                "confidence": {"score": 0.0, "label": "low", "note": "No chunks retrieved."},
                "retrieval_trace": {"routed_to": routed_sources if not req.doc_id else ["specific_doc"], "chunks_before_filter": 0}
            }

        raw_reranked = ranker.rerank(RerankRequest(
            query=req.question,
            passages=[
                {"id": str(i), "text": c.page_content, "meta": c.metadata}
                for i, c in enumerate(chunks)],))[:4]

        reranked = [_normalize_rerank_result(r) for r in raw_reranked]

        context = ""
        for chunk in reranked:
            meta      = chunk.get("meta", {})
            parent_id = meta.get("parent_id", "")
            row       = db_fetchone("SELECT text_content FROM parent_pages WHERE id=?", (parent_id,))
            if row:
                parent  = row[0]
                snippet = chunk.get("text", "")[:80]
                pos     = parent.find(snippet)
                if pos != -1:
                    context += (
                        f"\n\n[{parent_id}] (source: {meta.get('source_type','document')}, file: {meta.get('doc_name','')})\n"
                        f"{parent[max(0, pos - 300): pos + len(chunk.get('text', '')) + 300]}")
                else:
                    context += f"\n\n[{parent_id}] (source: {meta.get('source_type','document')}, file: {meta.get('doc_name','')})\n{chunk.get('text', '')}"

        answer = await (rag_prompt | llm).ainvoke(
            {"context": context, "question": req.question}
        )

        docs_map = {}
        for chunk in reranked:
            meta     = chunk.get("meta", {})
            pid      = meta.get("parent_id", "")
            did      = meta.get("doc_id", "")
            filename = meta.get("doc_name", "")
            src_type = meta.get("source_type", "document")
            sens     = meta.get("sensitivity", "general")

            page_str = pid.split("_page_")[-1]
            page_num = str(int(page_str) + 1) if page_str.isdigit() else "unknown"

            if did not in docs_map:
                docs_map[did] = {
                    "filename":    filename,
                    "doc_id":      did,
                    "source_type": src_type,
                    "sensitivity": sens,
                    "pages":       set(),
                    "chunk_ids":   []
                }
            docs_map[did]["pages"].add(page_num)
            docs_map[did]["chunk_ids"].append(pid)

        source_details = []
        for d in docs_map.values():
            sorted_pages = sorted(list(d["pages"]), key=lambda x: int(x) if x.isdigit() else x)
            source_details.append({
                "filename":    d["filename"],
                "doc_id":      d["doc_id"],
                "source_type": d["source_type"],
                "sensitivity": d["sensitivity"],
                "pages":       ", ".join(sorted_pages),
                "chunk_refs":  d["chunk_ids"],
            })

        confidence = compute_confidence(reranked)

        response_data = {
            "answer":     answer.content,
            "llm":        getattr(llm, "model", "unknown_model"),
            "sources":    source_details,
            "confidence": confidence,
            "retrieval_trace": {
                "cache_hit":     False,
                "routed_to":     routed_sources if not req.doc_id else ["specific_doc"],
                "chunks_retrieved": len(chunks),
                "chunks_reranked":  len(reranked),
                "queried_by":    {"username": user["username"], "role": user["role"]},
            }}

        with cache_lock:
            next_idx = faiss_index.ntotal
            cache_texts[next_idx] = response_data
            faiss_index.add(q_vec)

        log_audit(user, req.question, answer.content[:200], source_details)
        return response_data

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Query failed: {e}")


@app.get("/documents", summary="List Documents", tags=["Management"])
async def list_documents(x_api_key: Optional[str] = Header(None)):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required.")
    role = user["role"]
    allowed_sensitivity = ROLE_PERMISSIONS.get(role, ["general"])
    allowed_source_types = [s for s, roles in SOURCE_TYPE_ROLES.items() if role in roles]
    try:
        rows = db_fetchall(
            "SELECT doc_id, filename, file_format, source_type, total_pages, upload_time, sensitivity, access_roles "
            "FROM documents_registry ORDER BY upload_time DESC")
        docs = []
        for doc_id, filename, fmt, src_type, pages, uploaded_at, sens, a_roles in rows:
            fmt      = fmt or "pdf"
            src_type = src_type or "document"
            sens     = sens or "general"
            if sens not in allowed_sensitivity:
                continue
            if src_type not in allowed_source_types:
                continue
            try:
                chunks = len(get_chroma(fmt, src_type).get(where={"doc_id": doc_id})["ids"])
            except Exception:
                chunks = -1
            docs.append({
                "document_id":  doc_id,
                "filename":     filename,
                "format":       fmt,
                "source_type":  src_type,
                "sensitivity":  sens,
                "total_pages":  pages,
                "chunks":       chunks,
                "uploaded_at":  uploaded_at,
            })
        return {"total": len(docs), "visible_to_role": role, "documents": docs}
    except Exception as e:
        raise HTTPException(500, f"Database error: {e}")


@app.delete("/documents/{doc_id}", summary="Delete a Document", tags=["Management"])
async def delete_document(
    doc_id:    str = Path(..., description="Document ID to delete."),
    x_api_key: Optional[str] = Header(None),):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required.")
    if user["role"] not in ("admin",):
        raise HTTPException(403, "Only admins can delete documents.")
    try:
        row = db_fetchone(
            "SELECT filename, file_format, source_type FROM documents_registry WHERE doc_id=?", (doc_id,))
        if not row:
            raise HTTPException(404, f"Document '{doc_id}' not found.")
        _delete_document(doc_id, row[1] or "pdf", row[2] or "document")
        return {"message": f"'{row[0]}' deleted.", "document_id": doc_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Deletion failed: {e}")


@app.delete("/cache", summary="Clear Semantic Cache", tags=["System"])
async def clear_cache(x_api_key: Optional[str] = Header(None)):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required.")
    if user["role"] not in ("admin",):
        raise HTTPException(403, "Only admins can clear the cache.")
    _clear_cache_internal()
    return {"message": "Semantic cache cleared.", "entries": 0}


@app.get("/users", summary="List Users and Roles", tags=["Admin"])
async def list_users(x_api_key: Optional[str] = Header(None)):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required.")
    if user["role"] != "admin":
        raise HTTPException(403, "Only admins can view user information.")
    rows = db_fetchall("SELECT user_id, username, role, department FROM users")
    return {
        "total": len(rows),
        "users": [{"user_id": r[0], "username": r[1], "role": r[2], "department": r[3]} for r in rows]}
@app.get("/audit", summary="Query Audit Log", tags=["Admin"])
async def get_audit_log(
    limit:     int = 50,
    x_api_key: Optional[str] = Header(None),):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required.")
    if user["role"] not in ("admin", "compliance"):
        raise HTTPException(403, "Only admins and compliance officers can view audit logs.")
    rows = db_fetchall(
        "SELECT audit_id, username, role, question, answer_summary, sources_used, timestamp, access_denied "
        "FROM query_audit ORDER BY timestamp DESC LIMIT ?",
        (limit,))
    entries = []
    for r in rows:
        entries.append({
            "audit_id":      r[0],
            "username":      r[1],
            "role":          r[2],
            "question":      r[3],
            "answer_summary": r[4],
            "sources_used":  r[5],
            "timestamp":     r[6],
            "access_denied": bool(r[7]),})
    return {"total": len(entries), "audit_log": entries}


@app.get("/me", summary="Get Your User Info", tags=["Auth"])
async def get_me(x_api_key: Optional[str] = Header(None)):
    user = get_user_from_key(x_api_key)
    if not user:
        raise HTTPException(401, "Valid API key required.")
    allowed_sensitivity  = ROLE_PERMISSIONS.get(user["role"], ["general"])
    allowed_source_types = [s for s, roles in SOURCE_TYPE_ROLES.items() if user["role"] in roles]
    return {
        "username":             user["username"],
        "role":                 user["role"],
        "department":           user["department"],
        "can_access_sensitivity": allowed_sensitivity,
        "can_access_sources":   allowed_source_types,}