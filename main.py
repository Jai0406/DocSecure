import os
import io
import re
import csv
import json
import uuid
import faiss
import pymupdf
import spacy
import pickle
import hashlib
import shutil
import tempfile
import threading
import time
import unicodedata
import numpy as np
import calendar
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from collections import Counter
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import FastAPI, UploadFile, File, HTTPException, Path, BackgroundTasks, Header, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document
from langchain_community.embeddings.fastembed import FastEmbedEmbeddings
from langchain_chroma import Chroma
from flashrank import Ranker, RerankRequest
import docx as python_docx

from config import (
    APP_NAME, APP_TAGLINE, APP_VERSION,
    DATA_DIR, CHROMA_DIR, FAISS_DIM, FAISS_INDEX_FILE, FAISS_TEXTS_FILE, STORAGE_QUOTA_MB,
    GROQ_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY, LOCAL_OLLAMA_MODEL,
    EXACT_THRESHOLD, CROSS_FORMAT_THRESHOLD, UPDATE_THRESHOLD, CONTAINMENT_THRESHOLD,
    SOURCE_TYPE_LABELS, route_query_to_sources, is_sensitive_query, generate_with_cascade,
)
from database import (
    init_database, close_database,
    db_fetchone, db_fetchall, db_execute, db_executemany,
    require_auth, require_admin, employee_has_doc_access,
    strip_sat_from_documents, replace_sat_in_documents, log_audit,
)

init_database()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATE_FILE = os.path.join(BASE_DIR, "templates", "index.html")

# ==========================================
# NLP, EMBEDDINGS & VECTOR ENGINES
# ==========================================
print("Loading spaCy NLP model...")
try:
    nlp = spacy.load("en_core_web_sm")
except OSError:
    print("Warning: en_core_web_sm missing. Run: python -m spacy download en_core_web_sm")
    nlp = spacy.blank("en")

print("Loading FastEmbed (BAAI/bge-small-en-v1.5)...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank reranker...")
ranker = Ranker()

CHROMA_COLLECTIONS: dict[str, Chroma] = {
    "documents": Chroma(persist_directory=CHROMA_DIR, collection_name="unstructured_docs", embedding_function=embedder),
    "csv":       Chroma(persist_directory=CHROMA_DIR, collection_name="csv_data",          embedding_function=embedder),
    "json_log":  Chroma(persist_directory=CHROMA_DIR, collection_name="json_logs",         embedding_function=embedder),
    "report":    Chroma(persist_directory=CHROMA_DIR, collection_name="reports",           embedding_function=embedder),
}

SOURCE_TYPE_TO_COLLECTION = {
    "document": "documents",
    "report":   "report",
    "csv":      "csv",
    "json_log": "json_log",
    "audit":    "json_log",
}

FORMAT_TO_COLLECTION = {
    "pdf":  "documents",
    "docx": "documents",
    "csv":  "csv",
    "json": "json_log",
}


def get_chroma(fmt: str, source_type: str = "document") -> Chroma:
    key = SOURCE_TYPE_TO_COLLECTION.get(source_type) or FORMAT_TO_COLLECTION.get(fmt, "documents")
    return CHROMA_COLLECTIONS[key]


# ==========================================
# FAISS SEMANTIC CACHE
# ==========================================
cache_lock = threading.Lock()
if os.path.exists(FAISS_INDEX_FILE) and os.path.exists(FAISS_TEXTS_FILE):
    faiss_index = faiss.read_index(FAISS_INDEX_FILE)
    with open(FAISS_TEXTS_FILE, "rb") as f:
        cache_texts = pickle.load(f)
else:
    faiss_index = faiss.IndexFlatL2(FAISS_DIM)
    cache_texts = {}


def _clear_cache_internal():
    global faiss_index, cache_texts
    with cache_lock:
        faiss_index = faiss.IndexFlatL2(FAISS_DIM)
        cache_texts = {}

def _persist_cache_async():
    def _save():
        with cache_lock:
            faiss.write_index(faiss_index, FAISS_INDEX_FILE)
            with open(FAISS_TEXTS_FILE, "wb") as f:
                pickle.dump(cache_texts, f)
    threading.Thread(target=_save, daemon=True).start()

# ==========================================
# PARSING, DEDUP & SPACY HELPERS
# ==========================================
def compute_file_hash(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def extract_clean_words(pages) -> set:
    combined = " ".join(p.page_content for p in pages if p.page_content)
    combined = unicodedata.normalize("NFKC", combined)
    combined = re.sub(r'-\s*\n\s*', '', combined)
    return set(re.findall(r'[a-z]{3,}', combined.lower()))


def clean_page_noise(text: str) -> str:
    """Removes broken PDF table pipes, excess spaces, and duplicate lines without altering meaning."""
    lines = []
    seen = set()
    for raw_line in text.splitlines():
        line = re.sub(r'(?:\s*\|\s*){2,}', ' | ', raw_line)
        line = re.sub(r'[ \t]{2,}', ' ', line).strip(" |\t")
        if len(line) < 2:
            continue
        sig = re.sub(r'\W+', '', line.lower())
        if len(sig) > 25 and sig in seen:
            continue
        if len(sig) > 25:
            seen.add(sig)
        lines.append(line)
    return "\n".join(lines)


def strip_repeating_lines(pages):
    if len(pages) >= 3:
        norm = lambda l: re.sub(r'\d+', '#', l.strip().lower())
        cnt = Counter(
            n for p in pages
            for n in {norm(l) for l in p.page_content.splitlines() if l.strip()}
        )
        bad = {n for n, c in cnt.items() if c >= len(pages) * 0.5}
        for p in pages:
            p.page_content = "\n".join(
                l for l in p.page_content.splitlines() if norm(l) not in bad
            )
    for p in pages:
        p.page_content = clean_page_noise(p.page_content)
    return pages


BROAD_QUERY_TERMS = {
    "all", "types", "type", "list", "categories", "category", "explain",
    "compare", "difference", "differences", "summary", "summarize", "steps",
    "overview", "kinds", "classification", "models", "layers", "protocols",
}


def compress_page_for_query(page_text: str, question: str, q_entities: set, max_chars: int = 2400) -> str:
    """
    Safe NLP extractive pruning: keeps high-signal sentences + 1 neighbor sentence
    in original reading order so grammar/negations stay 100% intact while cutting noise.
    """
    cleaned = clean_page_noise(page_text)
    if len(cleaned) <= max_chars:
        return cleaned

    doc = nlp(cleaned[:12000])
    sents = [s.text.strip() for s in doc.sents if len(s.text.strip()) >= 12]
    if len(sents) <= 4:
        return cleaned[:max_chars]

    q_tokens = {
        t.lemma_.lower() for t in nlp(question)
        if not t.is_stop and not t.is_punct and len(t.text) > 2
    }

    scored = []
    for idx, s in enumerate(sents):
        s_low = s.lower()
        ent_hits = sum(1 for e in q_entities if e in s_low)
        tok_hits = sum(1 for tok in q_tokens if tok in s_low)
        is_heading = len(s) < 90 and (s.endswith(":") or s.istitle() or s.isupper())
        score = (ent_hits * 3.0) + (tok_hits * 1.5) + (1.2 if is_heading else 0.0)
        scored.append((score, idx))

    scored.sort(key=lambda x: x[0], reverse=True)
    keep_indices = set()
    budget = 0

    for score, idx in scored:
        if score <= 0 and keep_indices:
            break
        for neighbor in (idx - 1, idx, idx + 1):
            if 0 <= neighbor < len(sents) and neighbor not in keep_indices:
                added_len = len(sents[neighbor]) + 1
                if budget + added_len <= max_chars:
                    keep_indices.add(neighbor)
                    budget += added_len
        if budget >= max_chars * 0.9:
            break

    if not keep_indices:
        return cleaned[:max_chars]
    return "\n".join(sents[i] for i in sorted(keep_indices))


def compute_text_hash(word_set: set) -> str:
    return hashlib.sha256(" ".join(sorted(word_set)).encode()).hexdigest()


def jaccard_similarity(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def scan_pii_with_spacy(pages) -> str:
    sample = " ".join(p.page_content for p in pages[:5])[:12000]
    findings = set()
    if re.search(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', sample):
        findings.add("EMAIL")
    if re.search(r'\b(?:\+91[\-\s]?)?[6-9]\d{9}\b|\b\d{3}-\d{2}-\d{4}\b', sample):
        findings.add("PHONE/ID")
    if "ents" in nlp.pipe_names:
        doc = nlp(sample[:6000])
        findings.update(ent.label_ for ent in doc.ents if ent.label_ in {"PERSON", "ORG", "MONEY"})
    return ",".join(sorted(findings))


def extract_query_entities(question: str) -> set:
    entities = {w.lower() for w in re.findall(r'\b[A-Z][a-zA-Z0-9_-]{2,}\b', question)}
    if "ents" in nlp.pipe_names:
        doc = nlp(question)
        entities.update(ent.text.lower().strip() for ent in doc.ents)
    return entities


def load_pdf_pages_pymupdf(path: str) -> list:
    doc = pymupdf.open(path)
    pages = []
    has_images = False
    for page in doc:
        txt = page.get_text("text").strip()
        if txt:
            pages.append(Document(page_content=txt))
        elif page.get_images():
            has_images = True
    doc.close()
    if not pages and has_images:
        raise ValueError("Scanned image-only PDF detected. Upload a text-searchable PDF.")
    return strip_repeating_lines(pages)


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
    return [
        Document(page_content="\n".join(paragraphs[i:i + 50]))
        for i in range(0, len(paragraphs), 50)
        if "\n".join(paragraphs[i:i + 50]).strip()
    ]


def load_csv_pages(path: str) -> list:
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        rows = list(csv.DictReader(f))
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
    if isinstance(data, list):
        return [
            Document(page_content=json.dumps(data[i:i + 20], indent=2))
            for i in range(0, len(data), 20)
            if data[i:i + 20]
        ]
    if isinstance(data, dict):
        return [Document(page_content=json.dumps(data, indent=2))]
    return []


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
    raw_score   = float(reranked_chunks[0].get("score", 0.0))
    top_score   = min(0.99, max(0.0, raw_score))
    num_sources = len(set(c.get("meta", {}).get("doc_id", "") for c in reranked_chunks))
    if top_score >= 0.75:
        label = "high"
    elif top_score >= 0.45:
        label = "medium"
    else:
        label = "low"
    return {
        "score":        round(top_score, 2),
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
        print(f"Warning: ChromaDB delete failed for doc_id={doc_id}: {e}")
    _clear_cache_internal()


# ==========================================
# FASTAPI LIFESPAN & SCHEMAS
# ==========================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    with cache_lock:
        faiss.write_index(faiss_index, FAISS_INDEX_FILE)
        with open(FAISS_TEXTS_FILE, "wb") as f:
            pickle.dump(cache_texts, f)
    close_database()


app = FastAPI(
    title=f"{APP_NAME} Enterprise RAG API",
    version=APP_VERSION,
    description=f"{APP_TAGLINE} — Zero-Trust Enterprise Document Intelligence.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:8000", "http://localhost:8000"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class QueryRequest(BaseModel):
    question: str
    doc_id:   Optional[str] = None
    mode:     Optional[str] = "turbo"  # "turbo" or "local"


class CreateUserRequest(BaseModel):
    emp_id:            str
    first_name:        str
    last_name:         str
    department:        str
    job_title:         str
    email:             str
    reporting_manager: str
    career_level:      str = "CL-8"
    date_of_joining:   str = ""


class UpdateUserRequest(BaseModel):
    emp_id:            str
    first_name:        str
    last_name:         str
    department:        str
    job_title:         str
    email:             str
    reporting_manager: str
    career_level:      str = "CL-8"
    date_of_joining:   str = ""


JOB_STORE = {}


def process_document_bg(
    job_id: str,
    tmp_path: str,
    filename: str,
    fmt: str,
    source_type: str,
    sensitivity: str,
    allowed_employee_sats: str,
    allowed_departments: str,
    uploaded_by: str = "Admin",
):
    try:
        doc_id = str(uuid.uuid4())
        file_size = os.path.getsize(tmp_path) if os.path.exists(tmp_path) else 0
        JOB_STORE[job_id]["message"] = "Verifying file integrity..."

        fhash    = compute_file_hash(tmp_path)
        existing = db_fetchone("SELECT doc_id, filename FROM documents_registry WHERE file_hash=?", (fhash,))
        if existing:
            JOB_STORE[job_id] = {"status": "failed", "message": f"Denied: Exact file already exists as '{existing[1]}'."}
            return

        JOB_STORE[job_id]["message"] = "Extracting document text..."
        if fmt == "pdf":
            pages = load_pdf_pages_pymupdf(tmp_path)
        elif fmt == "docx":
            pages = load_docx_pages(tmp_path)
        elif fmt == "csv":
            pages = load_csv_pages(tmp_path)
        elif fmt == "json":
            pages = load_json_pages(tmp_path)
        else:
            pages = []

        if not pages:
            JOB_STORE[job_id] = {"status": "failed", "message": "Document contains no readable text."}
            return

        JOB_STORE[job_id]["message"] = "Running cross-format deduplication..."
        words     = extract_clean_words(pages)
        text_hash = compute_text_hash(words)

        DOC_FORMATS = ("pdf", "docx")
        cmp_formats = DOC_FORMATS if fmt in DOC_FORMATS else (fmt,)
        ph = ",".join("?" * len(cmp_formats))

        dup = db_fetchone(
            f"SELECT doc_id, filename FROM documents_registry WHERE text_hash=? AND file_format IN ({ph})",
            (text_hash, *cmp_formats),
        )
        if dup:
            JOB_STORE[job_id] = {"status": "failed", "message": f"Denied: Identical content already exists as '{dup[1]}'."}
            return

        best_id, best_name, best_score, inherited_sats, inherited_depts = None, None, 0.0, "", ""
        for eid, ename, ewset, efmt, esats, edepts in db_fetchall(
            f"SELECT doc_id, filename, word_set, file_format, allowed_employees, allowed_departments "
            f"FROM documents_registry WHERE file_format IN ({ph})",
            cmp_formats,
        ):
            if not ewset:
                continue
            old_words   = set(ewset.split(","))
            sim         = jaccard_similarity(words, old_words)
            containment = len(words & old_words) / len(old_words) if old_words else 0.0

            limit = EXACT_THRESHOLD if efmt == fmt else CROSS_FORMAT_THRESHOLD
            if sim >= limit:
                JOB_STORE[job_id] = {
                    "status": "failed",
                    "message": f"Denied: Duplicate of '{ename}' ({efmt.upper()}, {sim*100:.1f}% match).",
                }
                return

            if efmt == fmt and (sim >= UPDATE_THRESHOLD or containment >= CONTAINMENT_THRESHOLD):
                score = max(sim, containment)
                if score > best_score:
                    best_id, best_name, best_score = eid, ename, score
                    inherited_sats  = esats or ""
                    inherited_depts = edepts or ""

        JOB_STORE[job_id]["message"] = "Scanning PII & generating embeddings..."
        pii_summary    = scan_pii_with_spacy(pages)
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

        JOB_STORE[job_id]["message"] = "Committing to vault..."
        final_sats  = allowed_employee_sats
        final_depts = allowed_departments
        if best_id:
            prev = db_fetchone("SELECT file_format, source_type FROM documents_registry WHERE doc_id=?", (best_id,))
            _delete_document(best_id, prev[0] if prev else fmt, prev[1] if prev else source_type)
            if not final_sats.strip() and inherited_sats:
                final_sats = inherited_sats
            if not final_depts.strip() and inherited_depts:
                final_depts = inherited_depts

        db_execute(
            "INSERT INTO documents_registry "
            "(doc_id, filename, file_format, source_type, total_pages, file_size, uploaded_by, file_hash, text_hash, word_set, "
            "sensitivity, allowed_employees, allowed_departments, pii_summary) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                doc_id, filename, fmt, source_type, len(pages), file_size, uploaded_by, fhash, text_hash,
                ",".join(sorted(words)), sensitivity, final_sats, final_depts, pii_summary,
            ),
        )
        if parent_records:
            db_executemany("INSERT INTO parent_pages (id, text_content) VALUES (?,?)", parent_records)
        if child_chunks:
            get_chroma(fmt, source_type).add_documents(child_chunks)

        pii_note = f" [PII Detected: {pii_summary}]" if pii_summary and sensitivity == "general" else ""
        msg = (
            f"Updated version indexed (replaced '{best_name}', {best_score*100:.0f}% overlap).{pii_note}"
            if best_id
            else f"'{filename}' indexed successfully.{pii_note}"
        )
        JOB_STORE[job_id] = {"status": "done", "message": msg, "doc_id": doc_id, "pii_summary": pii_summary}
        threading.Timer(300.0, lambda: JOB_STORE.pop(job_id, None)).start()

    except Exception as e:
        JOB_STORE[job_id] = {"status": "failed", "message": str(e)}
        threading.Timer(300.0, lambda: JOB_STORE.pop(job_id, None)).start()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# ==========================================
# REST ENDPOINTS
# ==========================================

def touch_documents(sources: list):
    """Marks documents as recently used (shown as 'Last activity' on the Files page)."""
    for s in sources or []:
        did = s.get("doc_id") if isinstance(s, dict) else None
        if not did:
            continue
        try:
            db_execute("UPDATE documents_registry SET last_activity=CURRENT_TIMESTAMP WHERE doc_id=?", (did,))
        except Exception as e:
            print(f"last_activity update failed: {e}")
            
@app.get("/health", tags=["System"])
async def health_check():
    return {
        "status":  "ok",
        "brand":   APP_NAME,
        "tagline": APP_TAGLINE,
        "version": APP_VERSION,
        "engines": {
            "embeddings":    "BAAI/bge-small-en-v1.5",
            "reranker":      "FlashRank",
            "nlp":           "spaCy (en_core_web_sm)",
            "cloud_cascade": f"Groq ({bool(GROQ_API_KEY)}) -> Gemini ({bool(GEMINI_API_KEY)}) -> OpenRouter ({bool(OPENROUTER_API_KEY)})",
            "local_llm":     f"{LOCAL_OLLAMA_MODEL} (Ollama)",
            "vector_store":  "ChromaDB (4 collections)",
            "cache":         f"FAISS ({faiss_index.ntotal} entries)",
        },
    }


@app.get("/me", tags=["Auth"])
async def get_me(x_sat_token: Optional[str] = Header(None)):
    user = require_auth(x_sat_token)
    return {
        "emp_id":            user["emp_id"],
        "name":              user["full_name"],
        "department":        user["department"],
        "reporting_manager": user["reporting_manager"],
        "role":              user["role"],
        "job_title":         user.get("job_title", ""),
        "email":             user.get("email", ""),
        "career_level":      user.get("career_level", "CL-8"),
        "date_of_joining":   user.get("date_of_joining", ""),
        "local_model":       LOCAL_OLLAMA_MODEL,
    }

@app.get("/me/activity", tags=["Auth"])
async def my_activity(limit: int = 10, x_sat_token: Optional[str] = Header(None)):
    user  = require_auth(x_sat_token)
    limit = max(1, min(limit, 50))
    rows  = db_fetchall(
        "SELECT timestamp, question, engine_used, access_denied "
        "FROM query_audit WHERE user_id=? ORDER BY timestamp DESC LIMIT ?",
        (user["user_id"], limit),
    )
    return {
        "total": len(rows),
        "activity": [
            {
                "timestamp":     r[0],
                "question":      r[1],
                "engine_used":   r[2] or "unknown",
                "access_denied": bool(r[3]),
            }
            for r in rows
        ],
    }


@app.post("/users/create", tags=["Admin"])
async def create_user(req: CreateUserRequest, x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    if db_fetchone("SELECT emp_id FROM users WHERE emp_id=?", (req.emp_id,)):
        raise HTTPException(400, f"Employee ID '{req.emp_id}' already exists.")

    new_sat = f"sat-{uuid.uuid4().hex}"
    db_execute(
        "INSERT INTO users (user_id, emp_id, first_name, last_name, department, job_title, email, reporting_manager, career_level, date_of_joining, role, sat_token) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            str(uuid.uuid4()), req.emp_id, req.first_name, req.last_name,
            req.department, req.job_title, req.email, req.reporting_manager,
            req.career_level.strip() or "CL-8", req.date_of_joining.strip(), "employee", new_sat,
        ),
    )
    return {"message": f"Employee '{req.first_name} {req.last_name}' provisioned.", "emp_id": req.emp_id, "sat_token": new_sat}


@app.get("/users/list", tags=["Admin"])
async def list_users(x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    rows = db_fetchall(
        "SELECT user_id, emp_id, first_name, last_name, department, job_title, email, reporting_manager, role, sat_token, career_level, date_of_joining "
        "FROM users ORDER BY role DESC, last_name"
    )
    users = [
        {
            "user_id":           r[0],
            "emp_id":            r[1],
            "name":              f"{r[2]} {r[3]}".strip(),
            "first_name":        r[2],
            "last_name":         r[3],
            "department":        r[4],
            "job_title":         r[5],
            "email":             r[6],
            "reporting_manager": r[7],
            "role":              r[8],
            "sat_token":         r[9],
            "career_level":      r[10] or "CL-8",
            "date_of_joining":   r[11] or "",
        }
        for r in rows
    ]
    return {"total": len(users), "employees": users}


@app.patch("/users/{emp_id}", tags=["Admin"])
async def update_user(emp_id: str, req: UpdateUserRequest, x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    row = db_fetchone("SELECT user_id FROM users WHERE emp_id=?", (emp_id,))
    if not row:
        raise HTTPException(404, f"Employee '{emp_id}' not found.")
    new_emp_id = req.emp_id.strip().upper()
    if new_emp_id != emp_id and db_fetchone("SELECT emp_id FROM users WHERE emp_id=?", (new_emp_id,)):
        raise HTTPException(400, f"Employee ID '{new_emp_id}' already exists.")
    db_execute(
        "UPDATE users SET emp_id=?, first_name=?, last_name=?, department=?, job_title=?, email=?, reporting_manager=?, career_level=?, date_of_joining=? WHERE emp_id=?",
        (
            new_emp_id, req.first_name.strip(), req.last_name.strip(), req.department.strip(),
            req.job_title.strip(), req.email.strip(), req.reporting_manager.strip(),
            req.career_level.strip() or "CL-8", req.date_of_joining.strip(), emp_id,
        ),
    )
    _clear_cache_internal()
    return {"message": f"Updated {req.first_name} {req.last_name} ({new_emp_id}).", "emp_id": new_emp_id}


@app.post("/users/{emp_id}/reset-sat", tags=["Admin"])
async def reset_user_sat(emp_id: str, x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    if emp_id.upper().startswith("EMP-ADMIN"):
        raise HTTPException(403, "Super Admin SAT cannot be reset from here.")
    row = db_fetchone("SELECT first_name, last_name, sat_token FROM users WHERE emp_id=?", (emp_id,))
    if not row:
        raise HTTPException(404, f"Employee '{emp_id}' not found.")

    old_sat = row[2]
    new_sat = f"sat-{uuid.uuid4().hex}"
    db_execute("UPDATE users SET sat_token=? WHERE emp_id=?", (new_sat, emp_id))
    if old_sat:
        replace_sat_in_documents(old_sat, new_sat)
    _clear_cache_internal()
    full_name = f"{row[0]} {row[1]}".strip()
    return {
        "message": f"SAT reset for {full_name} ({emp_id}).",
        "emp_id": emp_id,
        "sat_token": new_sat,
    }


@app.delete("/users/delete/{emp_id}", tags=["Admin"])
async def delete_user(emp_id: str, x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    if emp_id.upper().startswith("EMP-ADMIN"):
        raise HTTPException(403, "Super Admin cannot be deleted.")
    row = db_fetchone("SELECT user_id, sat_token FROM users WHERE emp_id=?", (emp_id,))
    if not row:
        raise HTTPException(404, f"Employee '{emp_id}' not found.")
    db_execute("DELETE FROM users WHERE emp_id=?", (emp_id,))
    if row[1]:
        strip_sat_from_documents(row[1])
        _clear_cache_internal()
    return {"message": f"Employee {emp_id} revoked and ACLs purged."}


@app.post("/upload", tags=["Ingestion"])
async def upload_document(
    background_tasks:      BackgroundTasks,
    file:                  UploadFile = File(...),
    source_type:           Optional[str] = Form(None),
    sensitivity:           str = Form("general"),
    allowed_employee_sats: str = Form(""),
    allowed_departments:   str = Form(""),
    x_sat_token:           Optional[str] = Header(None),
):
    admin_user = require_admin(x_sat_token)
    uploader_label = f"{admin_user['full_name']} ({admin_user['emp_id']})"
    if sensitivity not in ["general", "confidential", "restricted"]:
        raise HTTPException(400, "Invalid sensitivity level.")

    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx", ".csv", ".json"]:
        raise HTTPException(400, "Accepted formats: PDF, DOCX, CSV, JSON.")

    fmt = ext.lstrip(".")
    resolved_source_type = source_type if source_type in SOURCE_TYPE_LABELS else FORMAT_TO_COLLECTION.get(fmt, "document")
    job_id = str(uuid.uuid4())
    fd, tmp_path = tempfile.mkstemp(suffix=ext)
    os.close(fd)
    with open(tmp_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    JOB_STORE[job_id] = {"status": "processing", "message": "Queued for ingestion..."}
    background_tasks.add_task(
        process_document_bg,
        job_id, tmp_path, file.filename, fmt, resolved_source_type, sensitivity,
        allowed_employee_sats, allowed_departments, uploader_label
    )
    return {"job_id": job_id, "status": "processing"}


@app.get("/upload/status/{job_id}", tags=["Ingestion"])
async def get_upload_status(job_id: str, x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    if job_id not in JOB_STORE:
        raise HTTPException(404, "Job not found.")
    return JOB_STORE[job_id]


@app.post("/query", tags=["Query"])
async def query_documents(req: QueryRequest, x_sat_token: Optional[str] = Header(None)):
    t_start = time.perf_counter()
    user = require_auth(x_sat_token)
    role = user["role"]
    requested_local = (req.mode or "turbo").lower() == "local"

    if is_sensitive_query(req.question) and role == "employee":
        log_audit(user, req.question, "BLOCKED: sensitive keyword guardrail", [], "guardrail", access_denied=True)
        raise HTTPException(403, "Query contains restricted keywords. Contact compliance or your manager.")

    try:
        q_vec = np.array([await run_in_threadpool(embedder.embed_query, req.question)], dtype=np.float32)
        req_scope = {
            "doc_id": (req.doc_id or "").strip(),
            "mode":   "local" if requested_local else "turbo",
        }

        with cache_lock:
            index_total = faiss_index.ntotal

        if index_total > 0:
            with cache_lock:
                dists, idxs = faiss_index.search(q_vec, k=min(5, faiss_index.ntotal))
            for dist, cache_key in zip(dists[0], idxs[0]):
                if cache_key < 0 or dist >= 0.14:
                    continue
                with cache_lock:
                    cached_result = cache_texts.get(int(cache_key))
                if not isinstance(cached_result, dict) or cached_result.get("_scope") != req_scope:
                    continue

                can_use_cache = True
                for src in cached_result.get("sources", []):
                    doc_row = db_fetchone(
                        "SELECT allowed_employees, allowed_departments FROM documents_registry WHERE doc_id=?",
                        (src.get("doc_id", ""),),
                    )
                    if not doc_row or not employee_has_doc_access(user, doc_row[0], doc_row[1]):
                        can_use_cache = False
                        break
                if not can_use_cache:
                    continue

                elapsed_s = round(max(0.01, time.perf_counter() - t_start), 2)
                res_copy = {k: v for k, v in cached_result.items() if k != "_scope"}
                raw_toks = int(res_copy.pop("_raw_tokens", 0) or 0)
                if raw_toks <= 0:
                    raw_toks = max(120, len(res_copy.get("answer", "")) // 3)
                res_copy["llm"] = f"semantic-cache ({res_copy.get('llm', '')})"
                res_copy["latency_s"] = elapsed_s
                res_copy["tokens_saved_pct"] = 100
                res_copy["retrieval_trace"] = {"cache_hit": True}
                log_audit(
                    user,
                    req.question,
                    res_copy.get("answer", "")[:200],
                    res_copy.get("sources", []),
                    res_copy["llm"],
                    cache_saved_tokens=raw_toks,
                    pruned_saved_tokens=0,
                    llm_tokens=0,
                )
                touch_documents(res_copy.get("sources", []))
                return res_copy
            
        if req.doc_id and req.doc_id.strip():
            doc_row = db_fetchone(
                "SELECT file_format, source_type, sensitivity, allowed_employees, allowed_departments "
                "FROM documents_registry WHERE doc_id=?",
                (req.doc_id,),
            )
            if not doc_row:
                raise HTTPException(404, "Target document not found.")
            doc_fmt, doc_source, _, doc_sats, doc_depts = doc_row
            if not employee_has_doc_access(user, doc_sats or "", doc_depts or ""):
                log_audit(user, req.question, "BLOCKED: unauthorized doc_id", [], "acl-guard", access_denied=True)
                raise HTTPException(403, "Access denied to selected document.")
            chunks = await run_in_threadpool(
                get_chroma(doc_fmt or "pdf", doc_source or "document").similarity_search,
                req.question, k=20, filter={"doc_id": req.doc_id},
            )
            routed_sources = [doc_source or "document"]
        else:
            routed_sources = route_query_to_sources(req.question)
            chunks = []
            for src_type in routed_sources:
                col_key   = SOURCE_TYPE_TO_COLLECTION.get(src_type, "documents")
                candidate = await run_in_threadpool(CHROMA_COLLECTIONS[col_key].similarity_search, req.question, k=12)
                for c in candidate:
                    drow = db_fetchone(
                        "SELECT allowed_employees, allowed_departments FROM documents_registry WHERE doc_id=?",
                        (c.metadata.get("doc_id", ""),),
                    )
                    if drow and employee_has_doc_access(user, drow[0] or "", drow[1] or ""):
                        chunks.append(c)

            if not chunks:
                fallback = await run_in_threadpool(CHROMA_COLLECTIONS["documents"].similarity_search, req.question, k=10)
                for c in fallback:
                    drow = db_fetchone(
                        "SELECT allowed_employees, allowed_departments FROM documents_registry WHERE doc_id=?",
                        (c.metadata.get("doc_id", ""),),
                    )
                    if drow and employee_has_doc_access(user, drow[0] or "", drow[1] or ""):
                        chunks.append(c)

        if not chunks:
            log_audit(user, req.question, "No accessible content matched.", [], "none")
            return {
                "answer": "No relevant information found across your authorized documents.",
                "llm": "retrieval/no-match",
                "sources": [],
                "confidence": {"score": 0.0, "label": "low", "note": "Zero authorized chunks matched."},
                "retrieval_trace": {"cache_hit": False, "routed_to": routed_sources, "chunks_found": 0},
            }

        rerank_request = RerankRequest(
            query=req.question,
            passages=[{"id": str(i), "text": c.page_content, "meta": c.metadata} for i, c in enumerate(chunks)],
        )
        raw_reranked = await run_in_threadpool(ranker.rerank, rerank_request)
        normalized = [_normalize_rerank_result(r) for r in raw_reranked]
        q_entities = extract_query_entities(req.question)
        if q_entities:
            for item in normalized:
                txt_low = item["text"].lower()
                hits = sum(1 for ent in q_entities if ent in txt_low)
                if hits:
                    item["score"] = float(item["score"]) + (0.08 * hits)
            normalized.sort(key=lambda x: x["score"], reverse=True)

        q_words = set(re.findall(r'[a-z]+', req.question.lower()))
        is_broad = bool(q_words & BROAD_QUERY_TERMS)
        top_score = float(normalized[0].get("score", 0.0)) if normalized else 0.0

        # Adaptive retrieval budget: specific high-confidence questions need fewer pages
        if not is_broad and top_score >= 0.85:
            reranked = normalized[:3]
            total_char_cap = 4500
            per_page_cap = 2200
        else:
            reranked = normalized[:6]
            total_char_cap = 9500
            per_page_cap = 2600

        # Calculate raw baseline context across all retrieved candidate pages vs pruned Top-K context
        all_candidate_pids = {
            c.metadata.get("parent_id", "")
            for c in chunks
            if c.metadata.get("parent_id", "")
        }
        raw_baseline_chars = 0
        for cpid in all_candidate_pids:
            prow = db_fetchone("SELECT LENGTH(text_content) FROM parent_pages WHERE id=?", (cpid,))
            if prow and prow[0]:
                raw_baseline_chars += int(prow[0])

        context = ""
        has_restricted_source = False
        seen_parents = set()
        for chunk in reranked:
            meta      = chunk.get("meta", {})
            parent_id = meta.get("parent_id", "")
            if meta.get("sensitivity") == "restricted":
                has_restricted_source = True
            if not parent_id or parent_id in seen_parents:
                continue
            seen_parents.add(parent_id)
            row = db_fetchone("SELECT text_content FROM parent_pages WHERE id=?", (parent_id,))
            if row and row[0]:
                compressed = compress_page_for_query(
                    row[0], req.question, q_entities, max_chars=per_page_cap
                )
                if len(context) + len(compressed) > total_char_cap:
                    remaining = max(0, total_char_cap - len(context))
                    if remaining > 300:
                        context += f"\n\n---\n{compressed[:remaining]}"
                    break
                context += f"\n\n---\n{compressed}"

        sent_chars = len(context.strip())
        raw_tokens = max(1, round(raw_baseline_chars / 4)) if raw_baseline_chars > 0 else max(1, round(sent_chars / 4))
        llm_tokens = max(1, round(sent_chars / 4)) if sent_chars > 0 else 0
        pruned_saved_tokens = max(0, raw_tokens - llm_tokens)

        if raw_baseline_chars > sent_chars and raw_baseline_chars > 0:
            tokens_saved_pct = min(99, max(0, round(((raw_baseline_chars - sent_chars) / raw_baseline_chars) * 100)))
        else:
            tokens_saved_pct = 0

        force_local = requested_local or has_restricted_source
        answer_text, engine_used = await generate_with_cascade(context, req.question, force_local=force_local)

        docs_map = {}
        for chunk in reranked:
            meta     = chunk.get("meta", {})
            pid      = meta.get("parent_id", "")
            did      = meta.get("doc_id", "")
            page_str = pid.split("_page_")[-1]
            page_num = str(int(page_str) + 1) if page_str.isdigit() else "1"
            if did not in docs_map:
                docs_map[did] = {
                    "filename":    meta.get("doc_name", ""),
                    "doc_id":      did,
                    "source_type": meta.get("source_type", "document"),
                    "sensitivity": meta.get("sensitivity", "general"),
                    "pages":       set(),
                    "chunk_refs":  [],
                }
            docs_map[did]["pages"].add(page_num)
            docs_map[did]["chunk_refs"].append(pid)

        for _did, _d in docs_map.items():
            _row = db_fetchone("SELECT filename FROM documents_registry WHERE doc_id=?", (_did,))
            if _row and _row[0]:
                _d["filename"] = _row[0]
                
        source_details = [
            {
                "filename":    d["filename"],
                "doc_id":      d["doc_id"],
                "source_type": d["source_type"],
                "sensitivity": d["sensitivity"],
                "pages":       ", ".join(sorted(d["pages"], key=lambda x: int(x) if x.isdigit() else x)),
                "chunk_refs":  d["chunk_refs"],
            }
            for d in docs_map.values()
        ]

        elapsed_s     = round(max(0.01, time.perf_counter() - t_start), 2)
        confidence    = compute_confidence(reranked)
        response_data = {
            "answer":           answer_text,
            "llm":              engine_used,
            "latency_s":        elapsed_s,
            "tokens_saved_pct": tokens_saved_pct,
            "sources":          source_details,
            "confidence":       confidence,
            "retrieval_trace": {
                "cache_hit":        False,
                "sovereign_locked": has_restricted_source,
                "entities_matched": sorted(q_entities),
                "routed_to":        routed_sources if not req.doc_id else ["specific_doc"],
                "chunks_retrieved": len(chunks),
                "chunks_used":      len(reranked),
            },
        }
    

        with cache_lock:
            next_idx = faiss_index.ntotal
            cache_texts[next_idx] = {**response_data, "_scope": req_scope, "_raw_tokens": raw_tokens}
            faiss_index.add(q_vec)
            
        _persist_cache_async()

        log_audit(
            user,
            req.question,
            answer_text[:200],
            source_details,
            engine_used,
            cache_saved_tokens=0,
            pruned_saved_tokens=pruned_saved_tokens,
            llm_tokens=llm_tokens,
        )
        touch_documents(source_details)
        return response_data

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Query failed: {e}")


@app.get("/documents", tags=["Management"])
async def list_documents(x_sat_token: Optional[str] = Header(None)):
    user = require_auth(x_sat_token)
    rows = db_fetchall(
        "SELECT doc_id, filename, file_format, source_type, total_pages, upload_time, "
        "sensitivity, allowed_employees, allowed_departments, pii_summary, last_activity, file_size, uploaded_by "
        "FROM documents_registry ORDER BY upload_time DESC"
    )
    docs = []
    for doc_id, filename, fmt, src_type, pages, uploaded_at, sens, allowed_sats, allowed_depts, pii, last_act, fsize, up_by in rows:
        if not employee_has_doc_access(user, allowed_sats or "", allowed_depts or ""):
            continue
        chunks = 0
        kb_val = (fsize or 0) / 1024.0
        size_kb = "—" if kb_val <= 0 else (f"{kb_val:.1f} KB" if kb_val < 10 else f"{round(kb_val)} KB")
        docs.append({
            "document_id":         doc_id,
            "filename":            filename,
            "format":              fmt or "pdf",
            "source_type":         src_type or "document",
            "sensitivity":         sens or "general",
            "total_pages":         pages,
            "chunks":              chunks,
            "uploaded_at":         uploaded_at,
            "last_activity":       last_act or uploaded_at,
            "file_size_kb":        size_kb,
            "uploaded_by":         up_by or "Admin",
            "allowed_sats":        (allowed_sats or "") if user["role"] == "admin" else "",
            "allowed_departments": allowed_depts or "",
            "pii_summary":         pii or "",
        })
    return {"total": len(docs), "documents": docs}


@app.delete("/documents/{doc_id}", tags=["Management"])
async def delete_document(doc_id: str = Path(...), x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    row = db_fetchone("SELECT filename, file_format, source_type FROM documents_registry WHERE doc_id=?", (doc_id,))
    if not row:
        raise HTTPException(404, "Document not found.")
    _delete_document(doc_id, row[1] or "pdf", row[2] or "document")
    return {"message": f"'{row[0]}' deleted.", "document_id": doc_id}

@app.patch("/documents/{doc_id}/rename", tags=["Management"])
async def rename_document(
    doc_id:      str = Path(...),
    new_name:    str = Form(...),
    x_sat_token: Optional[str] = Header(None),
):
    require_admin(x_sat_token)
    row = db_fetchone("SELECT filename FROM documents_registry WHERE doc_id=?", (doc_id,))
    if not row:
        raise HTTPException(404, "Document not found.")

    old_name = row[0] or ""
    name = os.path.basename(new_name.replace("\\", "/")).strip()
    if not name or len(name) > 150:
        raise HTTPException(400, "Enter a file name of up to 150 characters.")

    old_ext = os.path.splitext(old_name)[1]
    if old_ext and not name.lower().endswith(old_ext.lower()):
        name += old_ext

    db_execute(
        "UPDATE documents_registry SET filename=?, last_activity=CURRENT_TIMESTAMP WHERE doc_id=?",
        (name, doc_id),
    )
    _clear_cache_internal()
    return {"message": f"Renamed to '{name}'.", "doc_id": doc_id, "filename": name}

@app.patch("/documents/{doc_id}/access", tags=["Management"])
async def update_document_access(
    doc_id:                str = Path(...),
    sensitivity:           Optional[str] = Form(None),
    allowed_employee_sats: str = Form(""),
    allowed_departments:   str = Form(""),
    x_sat_token:           Optional[str] = Header(None),
):
    require_admin(x_sat_token)
    row = db_fetchone(
        "SELECT filename, file_format, source_type, sensitivity FROM documents_registry WHERE doc_id=?",
        (doc_id,),
    )
    if not row:
        raise HTTPException(404, "Document not found.")

    new_sens = sensitivity.strip().lower() if sensitivity else (row[3] or "general")
    if new_sens not in ["general", "confidential", "restricted"]:
        raise HTTPException(400, "Invalid sensitivity level.")

    db_execute(
        "UPDATE documents_registry SET sensitivity=?, allowed_employees=?, allowed_departments=?, last_activity=CURRENT_TIMESTAMP WHERE doc_id=?",
        (new_sens, allowed_employee_sats, allowed_departments, doc_id),
    )

    # Sync updated sensitivity into ChromaDB chunk metadata for sovereign lock enforcement
    try:
        chroma = get_chroma(row[1] or "pdf", row[2] or "document")
        existing = chroma.get(where={"doc_id": doc_id})
        if existing and existing.get("ids"):
            updated_metas = [{**(m or {}), "sensitivity": new_sens} for m in existing["metadatas"]]
            chroma._collection.update(ids=existing["ids"], metadatas=updated_metas)
    except Exception as e:
        print(f"Warning: ChromaDB sensitivity sync failed for doc_id={doc_id}: {e}")

    _clear_cache_internal()
    return {"message": f"Access & sensitivity updated for '{row[0]}'.", "doc_id": doc_id}


@app.delete("/cache", tags=["System"])
async def clear_cache(x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    _clear_cache_internal()
    return {"message": "Semantic cache purged.", "entries": 0}


@app.get("/audit", tags=["Admin"])
async def get_audit_log(limit: int = 100, x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    limit = max(1, min(limit, 500))
    rows = db_fetchall(
        "SELECT audit_id, emp_id, full_name, role, department, question, answer_summary, "
        "sources_used, engine_used, timestamp, access_denied "
        "FROM query_audit ORDER BY timestamp DESC LIMIT ?",
        (limit,),
    )
    return {
        "total": len(rows),
        "audit_log": [
            {
                "audit_id":       r[0],
                "emp_id":         r[1],
                "employee_name":  r[2],
                "role":           r[3],
                "department":     r[4],
                "question":       r[5],
                "answer_summary": r[6],
                "sources_used":   r[7],
                "engine_used":    r[8] or "unknown",
                "timestamp":      r[9],
                "access_denied":  bool(r[10]),
            }
            for r in rows
        ],
    }


@app.get("/audit/export", tags=["Admin"])
async def export_audit_csv(x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    ist = ZoneInfo("Asia/Kolkata")
    rows = db_fetchall(
        "SELECT timestamp, emp_id, full_name, role, department, question, answer_summary, engine_used, access_denied "
        "FROM query_audit ORDER BY timestamp DESC")

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Timestamp (IST)", "Employee ID", "Name", "Role", "Department", "Query", "Answer Summary", "Engine Used", "Blocked"])
    for r in rows:
        ts_str = r[0] or ""
        try:
            dt_utc = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            ts_ist = dt_utc.astimezone(ist).strftime("%Y-%m-%d %I:%M:%S %p IST")
        except Exception:
            ts_ist = ts_str
        writer.writerow([ts_ist, r[1], r[2], r[3], r[4], r[5], r[6], r[7], "YES" if r[8] else "NO"])

    buf.seek(0)
    now_ist = datetime.now(ist).strftime("%Y-%m-%d_%H-%M-%S_IST")
    filename = f"DocSecure_Audit_{now_ist}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.get("/admin/analytics", tags=["Admin"])
async def admin_analytics(x_sat_token: Optional[str] = Header(None)):
    require_admin(x_sat_token)
    ist = ZoneInfo("Asia/Kolkata")
    now_ist = datetime.now(ist)

    total_users = db_fetchone("SELECT COUNT(*) FROM users WHERE role='employee'")[0]
    total_docs  = db_fetchone("SELECT COUNT(*) FROM documents_registry")[0]
    total_q     = db_fetchone("SELECT COUNT(*) FROM query_audit")[0]
    blocked_q   = db_fetchone("SELECT COUNT(*) FROM query_audit WHERE access_denied=1")[0]

    type_rows = db_fetchall("SELECT UPPER(COALESCE(file_format, 'PDF')), COUNT(*) FROM documents_registry GROUP BY UPPER(COALESCE(file_format, 'PDF'))")
    dept_rows = db_fetchall("SELECT department, COUNT(*) FROM query_audit GROUP BY department")
    raw_ts    = db_fetchall("SELECT timestamp FROM query_audit WHERE timestamp IS NOT NULL")

    standard_depts = [
        "Engineering", "Executive", "Finance", "Human Resources",
        "IT", "Legal & Compliance", "Operations", "Security & IT", "Sales & Marketing",
    ]
    standard_lookup = {d.lower(): d for d in standard_depts}

    dept_count_map = {d: 0 for d in standard_depts}
    other_count = 0
    for dept_name, cnt in dept_rows:
        raw_d = (dept_name or "").strip()
        canonical = standard_lookup.get(raw_d.lower())
        if canonical:
            dept_count_map[canonical] += cnt
        else:
            other_count += cnt

    department_queries = [
        {"department": d, "count": dept_count_map[d]}
        for d in standard_depts
    ] + [{"department": "Other", "count": other_count}]

    daily_counts   = Counter()
    monthly_counts = Counter()

    for (ts_str,) in raw_ts:
        try:
            dt_utc = datetime.strptime(ts_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            dt_ist = dt_utc.astimezone(ist)
            daily_counts[dt_ist.strftime("%Y-%m-%d")] += 1
            monthly_counts[dt_ist.strftime("%Y-%m")] += 1
        except Exception:
            continue

    # 1. Daily: Current calendar month (e.g., Dec 1 to Dec 31)
    days_in_curr_month = calendar.monthrange(now_ist.year, now_ist.month)[1]
    curr_month_abbr = calendar.month_abbr[now_ist.month]
    current_month_trend = []
    for day_num in range(1, days_in_curr_month + 1):
        d_key = f"{now_ist.year}-{now_ist.month:02d}-{day_num:02d}"
        current_month_trend.append({
            "date": d_key,
            "label": f"{curr_month_abbr} {day_num}",
            "queries": daily_counts.get(d_key, 0),
        })

    # Keep last 366 days for Custom date range queries
    daily_trend = []
    for offset in range(365, -1, -1):
        dt_d = now_ist - timedelta(days=offset)
        d_key = dt_d.strftime("%Y-%m-%d")
        daily_trend.append({
            "date": d_key,
            "label": f"{calendar.month_abbr[dt_d.month]} {dt_d.day}",
            "queries": daily_counts.get(d_key, 0),
        })

    # 2. Weekly: Current week Sunday to Saturday
    days_since_sunday = (now_ist.weekday() + 1) % 7
    week_sunday = now_ist - timedelta(days=days_since_sunday)
    day_names = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
    weekly_trend = []
    for i in range(7):
        dt_w = week_sunday + timedelta(days=i)
        d_key = dt_w.strftime("%Y-%m-%d")
        weekly_trend.append({
            "date": d_key,
            "label": f"{day_names[i]} ({calendar.month_abbr[dt_w.month]} {dt_w.day})",
            "queries": daily_counts.get(d_key, 0),
        })

    # 3. Monthly: Full current year Jan to Dec
    monthly_trend = []
    for m in range(1, 13):
        key = f"{now_ist.year}-{m:02d}"
        monthly_trend.append({
            "date": key,
            "label": calendar.month_abbr[m],
            "queries": monthly_counts.get(key, 0),
        })

    def _dir_size_bytes(path: str) -> int:
        if not os.path.exists(path):
            return 0
        if os.path.isfile(path):
            return os.path.getsize(path)
        total = 0
        for root, _, files in os.walk(path):
            for fn in files:
                fp = os.path.join(root, fn)
                if os.path.exists(fp):
                    total += os.path.getsize(fp)
        return total

    used_bytes = _dir_size_bytes(DATA_DIR)
    used_mb = round(used_bytes / (1024 * 1024), 2)
    quota_mb = float(STORAGE_QUOTA_MB)
    free_mb = round(max(0.0, quota_mb - used_mb), 2)

    cache_q = db_fetchone("SELECT COUNT(*) FROM query_audit WHERE engine_used LIKE 'semantic-cache%'")[0]
    cache_rate = round((cache_q / total_q) * 100) if total_q > 0 else 0

    ov_row = db_fetchone(
        "SELECT COALESCE(SUM(cache_saved_tokens), 0), COALESCE(SUM(pruned_saved_tokens), 0), COALESCE(SUM(llm_tokens), 0) "
        "FROM query_audit WHERE access_denied=0"
    )
    cache_saved_total  = int(ov_row[0] or 0)
    pruned_saved_total = int(ov_row[1] or 0)
    llm_sent_total     = int(ov_row[2] or 0)
    raw_context_total  = cache_saved_total + pruned_saved_total + llm_sent_total
    saved_total        = cache_saved_total + pruned_saved_total
    reduction_pct      = round((saved_total / raw_context_total) * 100, 1) if raw_context_total > 0 else 0.0

    return {
        "server_today_ist": now_ist.strftime("%Y-%m-%d"),
        "month_days":       days_in_curr_month,
        "kpis": {
            "active_employees":  total_users,
            "indexed_documents": total_docs,
            "total_queries":     total_q,
            "blocked_attempts":  blocked_q,
            "cache_hit_rate":    cache_rate,
        },
        "storage": {
            "used_mb":  used_mb,
            "free_mb":  free_mb,
            "quota_mb": quota_mb,
        },
        "overhead": {
            "cache_tokens":  cache_saved_total,
            "pruned_tokens": pruned_saved_total,
            "llm_tokens":    llm_sent_total,
            "saved_tokens":  saved_total,
            "raw_tokens":    raw_context_total,
            "reduction_pct": reduction_pct,
        },
        "doc_types":           [{"type": r[0], "count": r[1]} for r in type_rows],
        "department_queries":  department_queries,
        "current_month_trend": current_month_trend,
        "daily_trend":         daily_trend,
        "weekly_trend":        weekly_trend,
        "monthly_trend":       monthly_trend,
    }


os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def serve_spa():
    return FileResponse(TEMPLATE_FILE)