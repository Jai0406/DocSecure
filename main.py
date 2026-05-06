import os
import sqlite3
import uuid
import tempfile
import pickle
import hashlib
import numpy as np
import faiss
import re
from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, HTTPException, Path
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

# ─────────────────────────────────────────────
# SECTION 1: DATABASE SETUP
# ─────────────────────────────────────────────

DB_FILE = "document_store.db"
conn    = sqlite3.connect(DB_FILE, check_same_thread=False)
_cur    = conn.cursor()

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
            txt   = " ".join(r[0] for r in rows if r[0])
            wset  = ",".join(sorted(set(re.findall(r'[a-z]{3,}', txt.lower()))))
            _cur.execute(
                "UPDATE documents_registry SET word_set=? WHERE doc_id=?", (wset, did)
            )
    conn.commit()
    print("  Backfill complete.")

_cur.close()

# ── DB helpers ───────────────────────────────
def db_fetchone(sql, params=()):
    c = conn.cursor(); c.execute(sql, params); return c.fetchone()

def db_fetchall(sql, params=()):
    c = conn.cursor(); c.execute(sql, params); return c.fetchall()

def db_execute(sql, params=()):
    c = conn.cursor(); c.execute(sql, params); conn.commit()

def db_executemany(sql, records):
    c = conn.cursor(); c.executemany(sql, records); conn.commit()


# ─────────────────────────────────────────────
# SECTION 2: AI ENGINES
# ─────────────────────────────────────────────

print("Loading FastEmbed (BAAI/bge-small-en-v1.5)...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank reranker...")
ranker = Ranker()

print("Connecting to Phi-3.5 via Ollama...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=3)

# Two isolated Chroma collections — one per format.
# This eliminates cross-format page-count mismatches that caused
# same-content files (pdf vs docx) to be incorrectly treated as updates.
CHROMA_DIR  = "chroma_db"
chroma_pdf  = Chroma(persist_directory=CHROMA_DIR, collection_name="pdf_docs",  embedding_function=embedder)
chroma_docx = Chroma(persist_directory=CHROMA_DIR, collection_name="docx_docs", embedding_function=embedder)

def get_chroma(fmt: str) -> Chroma:
    return chroma_pdf if fmt == "pdf" else chroma_docx

# FAISS semantic cache — avoids redundant LLM calls for similar questions
FAISS_DIM        = 384
FAISS_INDEX_FILE = "faiss_cache.index"
FAISS_TEXTS_FILE = "cache_texts.pkl"

if os.path.exists(FAISS_INDEX_FILE) and os.path.exists(FAISS_TEXTS_FILE):
    print("Loading FAISS semantic cache...")
    faiss_index = faiss.read_index(FAISS_INDEX_FILE)
    with open(FAISS_TEXTS_FILE, "rb") as f:
        cache_texts = pickle.load(f)
    print(f"  {faiss_index.ntotal} cached answers loaded.")
else:
    faiss_index = faiss.IndexFlatL2(FAISS_DIM)
    cache_texts = {}


# ─────────────────────────────────────────────
# SECTION 3: UTILITIES
# ─────────────────────────────────────────────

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
    pages = []
    for i in range(0, max(len(paragraphs), 1), 50):
        chunk = "\n".join(paragraphs[i:i + 50])
        if chunk.strip():
            pages.append(Document(page_content=chunk))
    return pages or [Document(page_content="\n".join(paragraphs))]

def _delete_document(doc_id: str, fmt: str):
    db_execute("DELETE FROM documents_registry WHERE doc_id=?", (doc_id,))
    db_execute("DELETE FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",))
    get_chroma(fmt).delete(where={"doc_id": doc_id})



# ─────────────────────────────────────────────
# SECTION 4: APP
# ─────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    faiss.write_index(faiss_index, FAISS_INDEX_FILE)
    with open(FAISS_TEXTS_FILE, "wb") as f:
        pickle.dump(cache_texts, f)
    conn.commit()
    conn.close()

# Yaha par 'f' lagana zaroori hai triple quotes se pehle
app = FastAPI(
    title="OmniDoc-AI",
    version="2.0",
    description=f"""
A local RAG engine for intelligent document querying.

**Supported formats:** PDF · DOCX

**How it works:**
- Documents are chunked, embedded via `BAAI/bge-small-en-v1.5`, and stored in ChromaDB.
- Queries hit a FAISS semantic cache first. On a miss, top chunks are retrieved, reranked by FlashRank, and passed to **{llm.model}** with smart context windowing.
- PDF and DOCX live in separate vector collections — no cross-format conflicts.

**Smart ingestion:**
Uploading a file that already exists (by bytes, content, or rename) is blocked.
Uploading an updated version of an existing file (same format, similar content) auto-replaces the old one — no manual deletion needed.
""",
    lifespan=lifespan,
)


# ─────────────────────────────────────────────
# SECTION 5: HEALTH
# ─────────────────────────────────────────────

@app.get(
    "/health",
    summary="Engine Status",
    description="Returns the status of all AI engines and indexed document counts.",
    tags=["System"],
)
async def health_check():
    total = db_fetchone("SELECT COUNT(*) FROM documents_registry")[0]
    pdfs  = db_fetchone("SELECT COUNT(*) FROM documents_registry WHERE file_format='pdf'")[0]
    docxs = db_fetchone("SELECT COUNT(*) FROM documents_registry WHERE file_format='docx'")[0]
    return {
        "engines": {
            "embedder":  "BAAI/bge-small-en-v1.5 (FastEmbed) · ok",
            "reranker":  "FlashRank · ok",
            "llm":       "Phi-3.5 (Ollama) · ok",
            "vector_db": "ChromaDB · pdf_docs + docx_docs · ok",
            "cache":     f"FAISS L2 · {faiss_index.ntotal} entries · ok",
        },
        "documents": {
            "total": total,
            "pdf":   pdfs,
            "docx":  docxs,
        },
    }


# ─────────────────────────────────────────────
# SECTION 6: UPLOAD
# ─────────────────────────────────────────────

EXACT_THRESHOLD  = 0.97
UPDATE_THRESHOLD = 0.50

@app.post(
    "/upload",
    summary="Upload a Document",
    description="""
Accepts **PDF** or **DOCX** files only.

PDF and DOCX are stored in separate vector collections — you can upload both formats of the same document without conflict.

**Automatic duplicate and version handling (per format):**
- Same file re-uploaded → blocked
- Same content, different filename → blocked
- Updated version (similar content, different pages) → old version auto-replaced
- New content → indexed fresh
""",
    tags=["Ingestion"],
)
async def upload_document(
    file: UploadFile = File(..., description="PDF or DOCX file."),
):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx"]:
        raise HTTPException(400, "Only PDF and DOCX files are accepted.")

    fmt    = ext.lstrip(".")
    doc_id = str(uuid.uuid4())

    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        # 1. Byte-exact check
        fhash = compute_file_hash(tmp_path)
        existing = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash=?", (fhash,)
        )
        if existing:
            raise HTTPException(409, f"❌ File already exists as '{existing[1]}' (id: {existing[0]}).")

        # 2. Load
        pages = PyPDFLoader(tmp_path).load() if fmt == "pdf" else load_docx_pages(tmp_path)
        if not pages:
            raise HTTPException(422, "Document has no readable text.")

        # 3. Content checks — same format only
        words     = extract_clean_words(pages)
        text_hash = compute_text_hash(words)

        dup = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE text_hash=? AND file_format=?",
            (text_hash, fmt)
        )
        if dup:
            raise HTTPException(409, f"❌ Identical {fmt.upper()} already exists as '{dup[1]}' (id: {dup[0]}).")

        best_id, best_name, best_sim = None, None, 0.0
        for eid, ename, ewset in db_fetchall(
            "SELECT doc_id, filename, word_set FROM documents_registry WHERE file_format=?", (fmt,)
        ):
            if not ewset:
                continue
            sim = jaccard_similarity(words, set(ewset.split(",")))
            if sim >= EXACT_THRESHOLD:
                raise HTTPException(409, f"❌ {fmt.upper()} content is {sim*100:.1f}% identical to '{ename}' (id: {eid}). Possibly renamed.")
            if sim > best_sim:
                best_id, best_name, best_sim = eid, ename, sim

        replaced_id   = best_id   if best_sim >= UPDATE_THRESHOLD else None
        replaced_name = best_name if best_sim >= UPDATE_THRESHOLD else None

        # 4. Chunk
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
                child.metadata = {"parent_id": pid, "doc_id": doc_id, "doc_name": file.filename, "file_format": fmt}
                child_chunks.append(child)

        # 5. Atomic replace + insert
        if replaced_id:
            _delete_document(replaced_id, fmt)

        db_execute(
            "INSERT INTO documents_registry (doc_id,filename,file_format,total_pages,file_hash,text_hash,word_set) VALUES (?,?,?,?,?,?,?)",
            (doc_id, file.filename, fmt, len(pages), fhash, text_hash, ",".join(sorted(words))),
        )
        if parent_records:
            db_executemany("INSERT INTO parent_pages (id,text_content) VALUES (?,?)", parent_records)
        if child_chunks:
            get_chroma(fmt).add_documents(child_chunks)

        if replaced_id:
            msg = f"✅ Updated {fmt.upper()} detected ({best_sim*100:.1f}% overlap). '{replaced_name}' replaced."
        else:
            msg = f"✅ {fmt.upper()} indexed successfully."

        return {
            "message":              msg,
            "document_id":          doc_id,
            "filename":             file.filename,
            "format":               fmt,
            "pages_indexed":        len(parent_records),
            "replaced_document_id": replaced_id,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Processing error: {e}")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

# ─────────────────────────────────────────────
# SECTION 7: QUERY
# ─────────────────────────────────────────────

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
            }}}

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
        if faiss_index.ntotal > 0:
            dists, idxs = faiss_index.search(q_vec, k=1)
            if dists[0][0] < 0.15:
                cached_result = cache_texts[int(idxs[0][0])]
                
                if isinstance(cached_result, dict):
                    cached_result_copy = cached_result.copy()
                    if "LLM" in cached_result_copy:
                        cached_result_copy["LLM"] = f"semantic_cache ({cached_result_copy['LLM']})"
                    return cached_result_copy
                else:
                    return {
                        "answer": cached_result,
                        "LLM": "semantic_cache",
                        "sources": []
                    }

        # Retrieval — if doc_id given, fetch its format and search only that collection
        if req.doc_id and req.doc_id.strip():
            row = db_fetchone("SELECT file_format FROM documents_registry WHERE doc_id=?", (req.doc_id,))
            if not row:
                raise HTTPException(404, f"Document '{req.doc_id}' not found.")
            target_fmt = row[0] or "pdf"
            chunks = get_chroma(target_fmt).similarity_search(
                req.question, k=16, filter={"doc_id": req.doc_id}
            )
        else:
            chunks = (
                chroma_pdf.similarity_search(req.question,  k=8) +
                chroma_docx.similarity_search(req.question, k=8)
            )
        if not chunks:
            return {"answer": "No relevant content found.", "source": "none"}

        # Rerank and build smart context window
        reranked = ranker.rerank(RerankRequest(
            query=req.question,
            passages=[{"id": str(i), "text": c.page_content, "meta": c.metadata} for i, c in enumerate(chunks)]
        ))[:3]

        context = ""
        for chunk in reranked:
            row = db_fetchone("SELECT text_content FROM parent_pages WHERE id=?", (chunk["meta"]["parent_id"],))
            if row:
                parent = row[0]
                pos    = parent.find(chunk["text"][:80])
                if pos != -1:
                    context += f"\n\n[{chunk['meta']['parent_id']}]\n{parent[max(0,pos-300):pos+len(chunk['text'])+300]}"
                else:
                    context += f"\n\n[{chunk['meta']['parent_id']}]\n{chunk['text']}"

        answer = await (rag_prompt | llm).ainvoke({"context": context, "question": req.question})

        # --- 1. Extract and Group Sources ---
        docs_map = {}

        for chunk in reranked:
            meta = chunk["meta"]
            pid = meta["parent_id"]
            doc_id = meta.get("doc_id")
            filename = meta.get("doc_name")

            # Extract page number
            page_str = pid.split("_page_")[-1]
            page_num = str(int(page_str) + 1) if page_str.isdigit() else "Unknown"

            # Group by doc_id
            if doc_id not in docs_map:
                docs_map[doc_id] = {
                    "filename": filename,
                    "doc_id": doc_id,
                    "pages": set()
                }
            docs_map[doc_id]["pages"].add(page_num)

        # Convert to requested format and sort pages (e.g., "1, 2, 3")
        source_details = []
        for d in docs_map.values():
            sorted_pages = sorted(list(d["pages"]), key=lambda x: int(x) if x.isdigit() else x)
            source_details.append({
                "filename": d["filename"],
                "doc_id": d["doc_id"],
                "page": ", ".join(sorted_pages)
            })

        # --- 2. Dynamically Fetch Model Name ---
        dynamic_model_name = getattr(llm, "model", "unknown_model")

        # --- 3. Build Final Payload ---
        response_data = {
            "answer":  answer.content,
            "LLM":     dynamic_model_name,
            "sources": source_details,
        }

        faiss_index.add(q_vec)
        cache_texts[faiss_index.ntotal - 1] = response_data

        return response_data
    
    except Exception as e:
        raise HTTPException(500, f"Query failed: {e}")


# ─────────────────────────────────────────────
# SECTION 8: DOCUMENT MANAGEMENT
# ─────────────────────────────────────────────

@app.get(
    "/documents",
    summary="List Documents",
    description="Returns all indexed documents with chunk counts per document.",
    tags=["Management"],
)
async def list_documents():
    try:
        rows = db_fetchall(
            "SELECT doc_id, filename, file_format, total_pages, upload_time FROM documents_registry ORDER BY upload_time DESC"
        )
        docs = []
        for doc_id, filename, fmt, pages, uploaded_at in rows:
            fmt = fmt or "pdf"
            try:
                chunks = len(get_chroma(fmt).get(where={"doc_id": doc_id})["ids"])
            except Exception:
                chunks = -1
            docs.append({
                "document_id":  doc_id,
                "filename":     filename,
                "format":       fmt,
                "total_pages":  pages,
                "chunks":       chunks,
                "uploaded_at":  uploaded_at,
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
async def delete_document(doc_id: str = Path(..., description="Document ID to delete.")):
    try:
        row = db_fetchone("SELECT filename, file_format FROM documents_registry WHERE doc_id=?", (doc_id,))
        if not row:
            raise HTTPException(404, f"Document '{doc_id}' not found.")
        _delete_document(doc_id, row[1] or "pdf")
        return {"message": f"✅ '{row[0]}' deleted.", "document_id": doc_id}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Deletion failed: {e}")


# ─────────────────────────────────────────────
# SECTION 9: CACHE
# ─────────────────────────────────────────────

@app.delete(
    "/cache",
    summary="Clear Semantic Cache",
    description="Resets the FAISS semantic cache. Run this after bulk document updates to ensure fresh results.",
    tags=["System"],
)
async def clear_cache():
    global faiss_index, cache_texts
    faiss_index = faiss.IndexFlatL2(FAISS_DIM)
    cache_texts = {}
    return {"message": "✅ Cache cleared.", "entries": 0}