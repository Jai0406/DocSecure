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
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, HTTPException, Path, BackgroundTasks, Header, Form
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
    CREATE TABLE IF NOT EXISTS users (
        user_id           TEXT PRIMARY KEY,
        emp_id            TEXT UNIQUE,
        first_name        TEXT,
        last_name         TEXT,
        department        TEXT,
        job_title         TEXT,
        email             TEXT,
        reporting_manager TEXT,
        role              TEXT DEFAULT 'employee',
        sat_token         TEXT UNIQUE
    )
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS documents_registry (
        doc_id             TEXT PRIMARY KEY,
        filename           TEXT,
        file_format        TEXT,
        source_type        TEXT DEFAULT 'document',
        total_pages        INTEGER,
        upload_time        DATETIME DEFAULT CURRENT_TIMESTAMP,
        file_hash          TEXT,
        text_hash          TEXT,
        word_set           TEXT,
        sensitivity        TEXT DEFAULT 'general',
        allowed_employees  TEXT DEFAULT ''
    )
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS query_audit (
        audit_id       TEXT PRIMARY KEY,
        user_id        TEXT,
        emp_id         TEXT,
        full_name      TEXT,
        role           TEXT,
        department     TEXT,
        question       TEXT,
        answer_summary TEXT,
        sources_used   TEXT,
        timestamp      DATETIME DEFAULT CURRENT_TIMESTAMP,
        access_denied  INTEGER DEFAULT 0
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

_doc_cols = [r[1] for r in _cur.execute("PRAGMA table_info(documents_registry)").fetchall()]
for _col in ["file_hash", "text_hash", "word_set", "file_format", "source_type", "sensitivity", "allowed_employees"]:
    if _col not in _doc_cols:
        _cur.execute(f"ALTER TABLE documents_registry ADD COLUMN {_col} TEXT")
        conn.commit()

_user_cols = [r[1] for r in _cur.execute("PRAGMA table_info(users)").fetchall()]
for _col in ["emp_id", "first_name", "last_name", "department", "job_title", "email", "reporting_manager", "sat_token"]:
    if _col not in _user_cols:
        _cur.execute(f"ALTER TABLE users ADD COLUMN {_col} TEXT")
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
                "UPDATE documents_registry SET word_set=? WHERE doc_id=?", (wset, did)
            )
    conn.commit()

_admin_check = _cur.execute(
    "SELECT COUNT(*) FROM users WHERE role='admin'"
).fetchone()[0]

ADMIN_SAT = os.environ.get("ADMIN_SAT_TOKEN", "")

if _admin_check == 0:
    if not ADMIN_SAT:
        ADMIN_SAT = f"sat-admin-{uuid.uuid4().hex[:20]}"
    _cur.execute(
        "INSERT INTO users (user_id, emp_id, first_name, last_name, department, reporting_manager, role, sat_token) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (str(uuid.uuid4()), "EMP-ADMIN-001", "Super", "Admin", "IT", "N/A", "admin", ADMIN_SAT)
    )
    conn.commit()
    print(f"\n{'='*55}")
    print(f"  ADMIN ACCOUNT CREATED")
    print(f"  SAT Token : {ADMIN_SAT}")
    print(f"  Keep this safe. Set ADMIN_SAT_TOKEN env var to reuse.")
    print(f"{'='*55}\n")
else:
    if ADMIN_SAT:
        _cur.execute(
            "UPDATE users SET sat_token=? WHERE role='admin'", (ADMIN_SAT,)
        )
        conn.commit()

_cur.close()


SENSITIVE_KEYWORDS = [
    "salary", "payroll", "termination", "legal dispute", "lawsuit",
    "password", "credentials", "pii", "ssn", "classified",
    "acquisition", "merger", "layoff", "insider",
]

SOURCE_TYPE_LABELS = ["document", "csv", "json_log", "audit", "report"]

QUERY_ROUTING_KEYWORDS = {
    "json_log": ["log", "alert", "event", "incident", "error", "warning", "trace"],
    "csv":      ["table", "row", "column", "dataset", "spreadsheet", "numbers", "figures", "data"],
    "audit":    ["compliance", "regulation", "policy violation", "access record", "who accessed"],
    "report":   ["report", "summary", "analysis", "findings", "recommendation", "technical"],
}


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


def get_user_from_sat(sat: str):
    if not sat or not sat.strip():
        return None
    row = db_fetchone(
        "SELECT user_id, emp_id, first_name, last_name, department, reporting_manager, role "
        "FROM users WHERE sat_token=?",
        (sat.strip(),)
    )
    if not row:
        return None
    return {
        "user_id":          row[0],
        "emp_id":           row[1],
        "first_name":       row[2],
        "last_name":        row[3],
        "full_name":        f"{row[2]} {row[3]}",
        "department":       row[4],
        "reporting_manager": row[5],
        "role":             row[6],
    }

def require_admin(sat: str):
    user = get_user_from_sat(sat)
    if not user:
        raise HTTPException(401, "A valid SAT token is required. Pass it as the X-Sat-Token header.")
    if user["role"] != "admin":
        raise HTTPException(403, "This action is restricted to the Super Admin only.")
    return user

def require_auth(sat: str):
    user = get_user_from_sat(sat)
    if not user:
        raise HTTPException(401, "A valid SAT token is required. Pass it as the X-Sat-Token header.")
    return user

def employee_has_doc_access(user: dict, allowed_employees_csv: str) -> bool:
    if user["role"] == "admin":
        return True
    if not allowed_employees_csv or not allowed_employees_csv.strip():
        return False
    allowed = [t.strip() for t in allowed_employees_csv.split(",") if t.strip()]
    user_sat = db_fetchone("SELECT sat_token FROM users WHERE user_id=?", (user["user_id"],))
    if not user_sat:
        return False
    return user_sat[0] in allowed

def is_sensitive_query(question: str) -> bool:
    q_lower = question.lower()
    return any(kw in q_lower for kw in SENSITIVE_KEYWORDS)

def log_audit(user: dict, question: str, answer_summary: str, sources: list, access_denied: bool = False):
    try:
        db_execute(
            "INSERT INTO query_audit "
            "(audit_id, user_id, emp_id, full_name, role, department, question, answer_summary, sources_used, access_denied) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                str(uuid.uuid4()),
                user.get("user_id",   "unknown"),
                user.get("emp_id",    "unknown"),
                user.get("full_name", "unknown"),
                user.get("role",      "unknown"),
                user.get("department","unknown"),
                question,
                answer_summary[:200] if answer_summary else "",
                json.dumps(sources),
                1 if access_denied else 0,
            )
        )
    except Exception as e:
        print(f"Audit log write failed: {e}")


print("Loading FastEmbed (BAAI/bge-small-en-v1.5)...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank reranker...")
ranker = Ranker()

SYSTEM_THREADS = int(os.environ.get("AEGISMIND_THREADS", 4))

print("Connecting to Phi-3.5 via Ollama...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=SYSTEM_THREADS)

CHROMA_DIR    = "chroma_db"
chroma_pdf    = Chroma(persist_directory=CHROMA_DIR, collection_name="pdf_docs",  embedding_function=embedder)
chroma_docx   = Chroma(persist_directory=CHROMA_DIR, collection_name="docx_docs", embedding_function=embedder)
chroma_csv    = Chroma(persist_directory=CHROMA_DIR, collection_name="csv_data",  embedding_function=embedder)
chroma_json   = Chroma(persist_directory=CHROMA_DIR, collection_name="json_logs", embedding_function=embedder)
chroma_report = Chroma(persist_directory=CHROMA_DIR, collection_name="reports",   embedding_function=embedder)

CHROMA_COLLECTION_MAP = {
    "json_log": chroma_json,
    "audit":    chroma_json,
    "csv":      chroma_csv,
    "report":   chroma_report,
    "document": chroma_pdf,
}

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

def route_query_to_sources(question: str) -> List[str]:
    q_lower = question.lower()
    matched = [st for st, kws in QUERY_ROUTING_KEYWORDS.items() if any(kw in q_lower for kw in kws)]
    return matched if matched else ["document", "report"]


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
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        rows   = list(reader)
    if not rows:
        return []
    headers = list(rows[0].keys())
    pages   = []
    for i in range(0, len(rows), 30):
        batch = rows[i:i + 30]
        lines = [" | ".join(f"{k}: {v}" for k, v in row.items() if str(v).strip()) for row in batch]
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
            text = json.dumps(data[i:i + 20], indent=2)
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
    top_score   = reranked_chunks[0].get("score", 0.0)
    num_sources = len(set(c.get("meta", {}).get("doc_id", "") for c in reranked_chunks))
    if top_score >= 0.75 and num_sources >= 2:
        label = "high"
    elif top_score >= 0.45:
        label = "medium"
    else:
        label = "low"
    return {
        "score":        round(float(top_score), 3),
        "label":        label,
        "sources_used": num_sources,
        "note":         f"Top reranker score {top_score:.2f} across {num_sources} source(s).",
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
        print(f"Warning: ChromaDB delete for doc_id={doc_id}: {e}")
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
    title="OmniDoc Enterprise RAG",
    version="2.0",
    description="""
A production-grade, secure, context-aware RAG pipeline for enterprise data.

**Auth:** Every endpoint requires an `X-Sat-Token` header (Secure Access Token).

**Two roles exist:**
- `admin` — full access: create users, upload docs, assign access, delete, view audit logs.
- `employee` — can only query documents that have been explicitly assigned to them by the admin.

**Document access is per-employee (ACL-based), not role-based.** Admin picks which employees
can see each document at upload time. Employees only see what they are allowed to see — nothing else.

**All queries are audit-logged** with employee ID, name, department, and sources accessed.
""",
    lifespan=lifespan,
)


rag_prompt = ChatPromptTemplate.from_template("""
You are a secure enterprise AI assistant. Answer using ONLY the information in the context provided.
Your primary goal is to add value by explaining the core essence of the context in clear, simple, and professional prose. Do not just copy-paste the text verbatim; synthesize it so it is easily digestible for the employee.

Strictly follow these execution constraints to optimize speed and clarity:
1. Focus entirely on simplifying and explaining the technical concepts using only the facts provided.
2. Do NOT add conversational fillers, unnecessary meta-commentary, or textbook conclusions (e.g., do NOT write "Therefore, balancing...", "In conclusion...", "This concept is crucial because..."). Get straight to the explanation.
3. Strictly no system IDs, hashes, or technical brackets like [doc_id] inside your text.

CONTEXT (retrieved from authorized enterprise data sources):
{context}

EMPLOYEE QUESTION:
{question}

ANSWER (clear, easily digestible explanation, strictly grounded in the provided facts):""")

class QueryRequest(BaseModel):
    question: str
    doc_id:   Optional[str] = None

    model_config = {
        "json_schema_extra": {
            "example": {
                "question": "What are the Q3 compliance requirements?",
                "doc_id":   "",
            }
        }
    }


class CreateUserRequest(BaseModel):
    emp_id:            str
    first_name:        str
    last_name:         str
    department:        str
    job_title:         str
    email:             str
    reporting_manager: str

    model_config = {
        "json_schema_extra": {
            "example": {
                "emp_id":            "EMP-2024-042",
                "first_name":        "Rahul",
                "last_name":         "Sharma",
                "department":        "Finance",
                "job_title":         "AI Engineer",
                "email":             "rahul.sharma@aegismindai.com",
                "reporting_manager": "Priya Mehta",
            }
        }
    }


EXACT_THRESHOLD  = 0.97
UPDATE_THRESHOLD = 0.50
JOB_STORE        = {}


def process_document_bg(
    job_id: str,
    tmp_path: str,
    filename: str,
    fmt: str,
    source_type: str,
    sensitivity: str,
    allowed_employee_sats: str,
):
    try:
        doc_id = str(uuid.uuid4())
        JOB_STORE[job_id]["message"] = "Analyzing file..."

        fhash    = compute_file_hash(tmp_path)
        existing = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash=?", (fhash,)
        )
        if existing:
            JOB_STORE[job_id] = {
                "status":  "failed",
                "message": f"This file already exists as '{existing[1]}' (id: {existing[0]}).",
            }
            return

        JOB_STORE[job_id]["message"] = "Extracting text..."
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

        JOB_STORE[job_id]["message"] = "Checking for duplicates..."
        words     = extract_clean_words(pages)
        text_hash = compute_text_hash(words)

        dup = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE text_hash=? AND file_format=?",
            (text_hash, fmt),
        )
        if dup:
            JOB_STORE[job_id] = {
                "status":  "failed",
                "message": f"Identical {fmt.upper()} already exists as '{dup[1]}' (id: {dup[0]}).",
            }
            return

        best_id, best_name, best_sim = None, None, 0.0
        for eid, ename, ewset in db_fetchall(
            "SELECT doc_id, filename, word_set FROM documents_registry WHERE file_format=?", (fmt,)
        ):
            if not ewset:
                continue
            sim = jaccard_similarity(words, set(ewset.split(",")))
            if sim >= EXACT_THRESHOLD:
                JOB_STORE[job_id] = {
                    "status":  "failed",
                    "message": f"{fmt.upper()} is {sim*100:.1f}% identical to '{ename}'. Looks like a rename.",
                }
                return
            if sim > best_sim:
                best_id, best_name, best_sim = eid, ename, sim

        replaced_id   = best_id   if best_sim >= UPDATE_THRESHOLD else None
        replaced_name = best_name if best_sim >= UPDATE_THRESHOLD else None

        JOB_STORE[job_id]["message"] = "Creating embeddings (this may take a moment)..."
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

        JOB_STORE[job_id]["message"] = "Saving to database and vector store..."
        if replaced_id:
            prev = db_fetchone(
                "SELECT file_format, source_type FROM documents_registry WHERE doc_id=?", (replaced_id,)
            )
            _delete_document(replaced_id, prev[0] if prev else fmt, prev[1] if prev else source_type)

        db_execute(
            "INSERT INTO documents_registry "
            "(doc_id, filename, file_format, source_type, total_pages, file_hash, text_hash, word_set, sensitivity, allowed_employees) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                doc_id, filename, fmt, source_type, len(pages),
                fhash, text_hash, ",".join(sorted(words)),
                sensitivity, allowed_employee_sats,
            ),
        )
        if parent_records:
            db_executemany("INSERT INTO parent_pages (id, text_content) VALUES (?,?)", parent_records)
        if child_chunks:
            get_chroma(fmt, source_type).add_documents(child_chunks)

        msg = (
            f"Updated version detected ({best_sim*100:.1f}% overlap with '{replaced_name}'). Old version replaced."
            if replaced_id
            else f"'{filename}' indexed successfully as [{source_type}]."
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


@app.get("/health", summary="System Health", tags=["System"])
async def health_check():
    return {
        "status": "ok",
        "version": "2.0",
        "engines": {
            "embeddings":   "BAAI/bge-small-en-v1.5 (FastEmbed)",
            "reranker":     "FlashRank",
            "llm":          "phi3.5 (Ollama)",
            "vector_store": "ChromaDB (5 collections)",
            "cache":        f"FAISS ({faiss_index.ntotal} entries)",
        },
        "auth_model": "SAT (Secure Access Token)",
        "access_model": "Per-employee ACL on every document",
    }


@app.get("/me", summary="Who Am I", tags=["Auth"])
async def get_me(x_sat_token: Optional[str] = Header(None)):
    user = require_auth(x_sat_token)
    return {
        "emp_id":            user["emp_id"],
        "name":              user["full_name"],
        "department":        user["department"],
        "reporting_manager": user["reporting_manager"],
        "role":              user["role"],
    }


@app.post("/users/create", summary="Create Employee (Admin Only)", tags=["Admin"])
async def create_user(
    req:           CreateUserRequest,
    x_sat_token:   Optional[str] = Header(None),
):
    require_admin(x_sat_token)

    existing = db_fetchone("SELECT emp_id FROM users WHERE emp_id=?", (req.emp_id,))
    if existing:
        raise HTTPException(400, f"Employee ID '{req.emp_id}' already exists.")

    new_sat     = f"sat-{uuid.uuid4().hex}"
    new_user_id = str(uuid.uuid4())

    db_execute(
        "INSERT INTO users (user_id, emp_id, first_name, last_name, department, job_title, email, reporting_manager, role, sat_token) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            new_user_id,
            req.emp_id,
            req.first_name,
            req.last_name,
            req.department,
            req.job_title,
            req.email,
            req.reporting_manager,
            "employee",
            new_sat,
        ),
    )

    return {
        "message":    f"Employee '{req.first_name} {req.last_name}' created successfully.",
        "emp_id":     req.emp_id,
        "sat_token":  new_sat,
        "note":       "Share this SAT token with the employee. It is their login credential.",
    }


@app.get("/users/list", summary="List All Employees (Admin Only)", tags=["Admin"])
async def list_users(x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    rows = db_fetchall(
        "SELECT user_id, emp_id, first_name, last_name, department, job_title, email, reporting_manager, role, sat_token "
        "FROM users ORDER BY role DESC, last_name"
    )
    users = []
    for r in rows:
        users.append({
            "user_id":           r[0],
            "emp_id":            r[1],
            "name":              f"{r[2]} {r[3]}",
            "first_name":        r[2],
            "last_name":         r[3],
            "department":        r[4],
            "job_title":         r[5],
            "email":             r[6],
            "reporting_manager": r[7],
            "role":              r[8],
            "sat_token":         r[9],
        })
    return {"total": len(users), "employees": users}

@app.post("/upload", summary="Upload Document (Admin Only)", tags=["Ingestion"])
async def upload_document(
    background_tasks:      BackgroundTasks,
    file:                  UploadFile = File(..., description="PDF, DOCX, CSV, or JSON file."),
    source_type:           str = Form("document", description="document | csv | json_log | audit | report"),
    sensitivity:           str = Form("general",  description="general | confidential | restricted"),
    allowed_employee_sats: str = Form("",         description="Comma-separated SAT tokens of employees who can access this document. Leave empty to grant access to no one (admin-only doc)."),
    x_sat_token:           Optional[str] = Header(None),
):
    require_admin(x_sat_token)

    if source_type not in SOURCE_TYPE_LABELS:
        raise HTTPException(400, f"Invalid source_type. Must be one of: {SOURCE_TYPE_LABELS}")
    if sensitivity not in ["general", "confidential", "restricted"]:
        raise HTTPException(400, "Invalid sensitivity. Must be: general, confidential, or restricted.")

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

    JOB_STORE[job_id] = {"status": "processing", "message": "File received, queued for processing..."}
    background_tasks.add_task(
        process_document_bg,
        job_id, tmp_path, file.filename, fmt, source_type, sensitivity, allowed_employee_sats,
    )
    return {
        "job_id":  job_id,
        "status":  "processing",
        "message": "Upload accepted. Poll /upload/status/{job_id} to track progress.",
    }


@app.get("/upload/status/{job_id}", summary="Upload Job Status", tags=["Ingestion"])
async def get_upload_status(
    job_id:      str,
    x_sat_token: Optional[str] = Header(None),
):
    require_auth(x_sat_token)
    if job_id not in JOB_STORE:
        raise HTTPException(404, "Job not found or already expired.")
    return JOB_STORE[job_id]


@app.post("/query", summary="Query Documents", tags=["Query"])
async def query_documents(
    req:         QueryRequest,
    x_sat_token: Optional[str] = Header(None),
):
    user = require_auth(x_sat_token)
    role = user["role"]

    if is_sensitive_query(req.question) and role == "employee":
        log_audit(user, req.question, "BLOCKED: sensitive query", [], access_denied=True)
        raise HTTPException(
            403,
            "Your query contains terms associated with restricted information. "
            "Please reach out to your manager or the compliance team."
        )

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
                    can_use_cache = True
                    if isinstance(cached_result, dict):
                        for src in cached_result.get("sources", []):
                            doc_row = db_fetchone(
                                "SELECT allowed_employees FROM documents_registry WHERE doc_id=?",
                                (src.get("doc_id", ""),)
                            )
                            if not doc_row or not employee_has_doc_access(user, doc_row[0]):
                                can_use_cache = False
                                break
                    if can_use_cache:
                        if isinstance(cached_result, dict):
                            result_copy = cached_result.copy()
                            result_copy["llm"] = f"semantic_cache ({result_copy.get('llm', '')})"
                            result_copy["retrieval_trace"] = {"cache_hit": True}
                            log_audit(user, req.question, result_copy.get("answer", "")[:200], result_copy.get("sources", []))
                            return result_copy
                        log_audit(user, req.question, str(cached_result)[:200], [])
                        return {"answer": cached_result, "llm": "semantic_cache", "sources": [], "retrieval_trace": {"cache_hit": True}}

        if req.doc_id and req.doc_id.strip():
            doc_row = db_fetchone(
                "SELECT file_format, source_type, sensitivity, allowed_employees FROM documents_registry WHERE doc_id=?",
                (req.doc_id,)
            )
            if not doc_row:
                raise HTTPException(404, f"Document '{req.doc_id}' not found.")
            doc_fmt, doc_source, doc_sens, doc_allowed = (
                doc_row[0] or "pdf", doc_row[1] or "document", doc_row[2] or "general", doc_row[3] or ""
            )
            if not employee_has_doc_access(user, doc_allowed):
                log_audit(user, req.question, "BLOCKED: no ACL access to document", [], access_denied=True)
                raise HTTPException(403, "You do not have access to this document.")
            chunks         = get_chroma(doc_fmt, doc_source).similarity_search(req.question, k=16, filter={"doc_id": req.doc_id})
            routed_sources = [doc_source]
        else:
            routed_sources = route_query_to_sources(req.question)
            chunks = []
            for src_type in routed_sources:
                target    = CHROMA_COLLECTION_MAP.get(src_type, chroma_pdf)
                candidate = target.similarity_search(req.question, k=8)
                for c in candidate:
                    cdoc_id = c.metadata.get("doc_id", "")
                    drow    = db_fetchone(
                        "SELECT allowed_employees FROM documents_registry WHERE doc_id=?", (cdoc_id,)
                    )
                    if drow and employee_has_doc_access(user, drow[0]):
                        chunks.append(c)

            if not chunks:
                fallback = chroma_pdf.similarity_search(req.question, k=6) + chroma_docx.similarity_search(req.question, k=6)
                for c in fallback:
                    cdoc_id = c.metadata.get("doc_id", "")
                    drow    = db_fetchone(
                        "SELECT allowed_employees FROM documents_registry WHERE doc_id=?", (cdoc_id,)
                    )
                    if drow and employee_has_doc_access(user, drow[0]):
                        chunks.append(c)

        if not chunks:
            log_audit(user, req.question, "No accessible content found.", [])
            return {
                "answer":    "No relevant content was found in the documents you have access to.",
                "sources":   [],
                "confidence": {"score": 0.0, "label": "low", "note": "No chunks retrieved after ACL filtering."},
                "retrieval_trace": {
                    "cache_hit":    False,
                    "routed_to":    routed_sources if not req.doc_id else ["specific_doc"],
                    "chunks_found": 0,
                },
            }

        raw_reranked = ranker.rerank(RerankRequest(
            query=req.question,
            passages=[
                {"id": str(i), "text": c.page_content, "meta": c.metadata}
                for i, c in enumerate(chunks)
            ],
        ))[:4]

        reranked = [_normalize_rerank_result(r) for r in raw_reranked]

        context = ""
        for chunk in reranked:
            meta      = chunk.get("meta", {})
            parent_id = meta.get("parent_id", "")
            doc_name  = meta.get("doc_name", "Unknown File")
            
            row       = db_fetchone("SELECT text_content FROM parent_pages WHERE id=?", (parent_id,))
            if row:
                parent  = row[0]
                snippet = chunk.get("text", "")[:80]
                pos     = parent.find(snippet)
                if pos != -1:
                    window = parent[max(0, pos - 300): pos + len(chunk.get("text", "")) + 300]
                    context += f"\n\n[Source File: {doc_name}]\n{window}"
                else:
                    context += f"\n\n[Source File: {doc_name}]\n{chunk.get('text','')}"

        answer = await (rag_prompt | llm).ainvoke({"context": context, "question": req.question})

        docs_map = {}
        for chunk in reranked:
            meta     = chunk.get("meta", {})
            pid      = meta.get("parent_id", "")
            did      = meta.get("doc_id", "")
            fname    = meta.get("doc_name", "")
            src_type = meta.get("source_type", "document")
            sens     = meta.get("sensitivity", "general")
            page_str = pid.split("_page_")[-1]
            page_num = str(int(page_str) + 1) if page_str.isdigit() else "unknown"
            if did not in docs_map:
                docs_map[did] = {
                    "filename":    fname,
                    "doc_id":      did,
                    "source_type": src_type,
                    "sensitivity": sens,
                    "pages":       set(),
                    "chunk_refs":  [],
                }
            docs_map[did]["pages"].add(page_num)
            docs_map[did]["chunk_refs"].append(pid)

        source_details = []
        for d in docs_map.values():
            sorted_pages = sorted(list(d["pages"]), key=lambda x: int(x) if x.isdigit() else x)
            source_details.append({
                "filename":    d["filename"],
                "doc_id":      d["doc_id"],
                "source_type": d["source_type"],
                "sensitivity": d["sensitivity"],
                "pages":       ", ".join(sorted_pages),
                "chunk_refs":  d["chunk_refs"],
            })

        confidence = compute_confidence(reranked)

        response_data = {
            "answer":     answer.content,
            "llm":        getattr(llm, "model", "unknown_model"),
            "sources":    source_details,
            "confidence": confidence,
            "retrieval_trace": {
                "cache_hit":       False,
                "routed_to":       routed_sources if not req.doc_id else ["specific_doc"],
                "chunks_retrieved": len(chunks),
                "chunks_reranked":  len(reranked),
                "queried_by": {
                    "emp_id":     user["emp_id"],
                    "name":       user["full_name"],
                    "department": user["department"],
                    "role":       user["role"],
                },
            },
        }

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


@app.get("/documents", summary="List Accessible Documents", tags=["Management"])
async def list_documents(x_sat_token: Optional[str] = Header(None)):
    user = require_auth(x_sat_token)
    rows = db_fetchall(
        "SELECT doc_id, filename, file_format, source_type, total_pages, upload_time, sensitivity, allowed_employees "
        "FROM documents_registry ORDER BY upload_time DESC"
    )
    docs = []
    for doc_id, filename, fmt, src_type, pages, uploaded_at, sens, allowed in rows:
        if not employee_has_doc_access(user, allowed or ""):
            continue
        try:
            chunks = len(get_chroma(fmt or "pdf", src_type or "document").get(where={"doc_id": doc_id})["ids"])
        except Exception:
            chunks = -1
        docs.append({
            "document_id":  doc_id,
            "filename":     filename,
            "format":       fmt or "pdf",
            "source_type":  src_type or "document",
            "sensitivity":  sens or "general",
            "total_pages":  pages,
            "chunks":       chunks,
            "uploaded_at":  uploaded_at,
            "allowed_sats": allowed or ""
        })
    return {"total": len(docs), "documents": docs}


@app.delete("/documents/{doc_id}", summary="Delete Document (Admin Only)", tags=["Management"])
async def delete_document(
    doc_id:      str = Path(..., description="Document ID to delete."),
    x_sat_token: Optional[str] = Header(None),
):
    require_admin(x_sat_token)
    row = db_fetchone(
        "SELECT filename, file_format, source_type FROM documents_registry WHERE doc_id=?", (doc_id,)
    )
    if not row:
        raise HTTPException(404, f"Document '{doc_id}' not found.")
    try:
        _delete_document(doc_id, row[1] or "pdf", row[2] or "document")
        return {"message": f"'{row[0]}' has been permanently deleted.", "document_id": doc_id}
    except Exception as e:
        raise HTTPException(500, f"Deletion failed: {e}")
    
    
@app.delete("/users/delete/{emp_id}", summary="Delete Employee (Admin Only)", tags=["Admin"])
async def delete_user(
    emp_id:      str,
    x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    
    # Check if trying to delete admin
    if emp_id.upper().startswith("EMP-ADMIN"):
        raise HTTPException(403, "Super Admin cannot be deleted.")
        
    row = db_fetchone("SELECT user_id FROM users WHERE emp_id=?", (emp_id,))
    if not row:
        raise HTTPException(404, f"Employee '{emp_id}' not found in database.")
    
    # Permanently delete user
    db_execute("DELETE FROM users WHERE emp_id=?", (emp_id,))
    return {"message": f"Employee {emp_id} has been permanently removed from the system."}




@app.patch("/documents/{doc_id}/access", summary="Update Document Employee Access (Admin Only)", tags=["Management"])
async def update_document_access(
    doc_id:                str = Path(..., description="Document ID."),
    allowed_employee_sats: str = Form(..., description="New comma-separated SAT tokens with access. Replaces existing list."),
    x_sat_token:           Optional[str] = Header(None),
):
    require_admin(x_sat_token)
    row = db_fetchone("SELECT filename FROM documents_registry WHERE doc_id=?", (doc_id,))
    if not row:
        raise HTTPException(404, f"Document '{doc_id}' not found.")
    db_execute(
        "UPDATE documents_registry SET allowed_employees=? WHERE doc_id=?",
        (allowed_employee_sats, doc_id)
    )
    _clear_cache_internal()
    return {
        "message":  f"Access list for '{row[0]}' updated.",
        "doc_id":   doc_id,
        "new_access": allowed_employee_sats,
    }


@app.delete("/cache", summary="Clear Semantic Cache (Admin Only)", tags=["System"])
async def clear_cache(x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    _clear_cache_internal()
    return {"message": "Semantic cache cleared successfully.", "entries": 0}


@app.get("/audit", summary="Audit Log (Admin Only)", tags=["Admin"])
async def get_audit_log(
    limit:       int = 100,
    x_sat_token: Optional[str] = Header(None),
):
    require_admin(x_sat_token)
    rows = db_fetchall(
        "SELECT audit_id, emp_id, full_name, role, department, question, answer_summary, "
        "sources_used, timestamp, access_denied "
        "FROM query_audit ORDER BY timestamp DESC LIMIT ?",
        (limit,)
    )
    entries = []
    for r in rows:
        entries.append({
            "audit_id":       r[0],
            "emp_id":         r[1],
            "employee_name":  r[2],
            "role":           r[3],
            "department":     r[4],
            "question":       r[5],
            "answer_summary": r[6],
            "sources_used":   r[7],
            "timestamp":      r[8],
            "access_denied":  bool(r[9]),
        })
    return {"total": len(entries), "audit_log": entries}