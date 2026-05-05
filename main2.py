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

# LangChain & Document Processing
from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.documents import Document
import docx as python_docx

# AI Models & Vector Databases
from langchain_community.embeddings.fastembed import FastEmbedEmbeddings
from langchain_core.prompts import ChatPromptTemplate
from langchain_chroma import Chroma
from langchain_ollama import ChatOllama
from flashrank import Ranker, RerankRequest
import shutil

# ─────────────────────────────────────────────
# SECTION 1: GLOBAL SETUP & DATABASES
# ─────────────────────────────────────────────

DB_FILE = "document_store.db"
conn = sqlite3.connect(DB_FILE, check_same_thread=False)
_cur = conn.cursor()

# ── Schema ───────────────────────────────────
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

# Safe column migrations for existing DBs
_existing_cols = [
    row[1] for row in _cur.execute("PRAGMA table_info(documents_registry)").fetchall()
]
for col in ["file_hash", "text_hash", "word_set", "file_format"]:
    if col not in _existing_cols:
        _cur.execute(f"ALTER TABLE documents_registry ADD COLUMN {col} TEXT")
        conn.commit()

# Backfill file_format for old records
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
    CREATE UNIQUE INDEX IF NOT EXISTS idx_file_hash ON documents_registry(file_hash)
    WHERE file_hash IS NOT NULL
""")
_cur.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS idx_text_hash ON documents_registry(text_hash)
    WHERE text_hash IS NOT NULL
""")
conn.commit()

_cur.execute("""
    CREATE TABLE IF NOT EXISTS parent_pages (
        id           TEXT PRIMARY KEY,
        text_content TEXT
    )
""")
conn.commit()

# ── Backfill NULL word_sets ───────────────────
_null_docs = _cur.execute(
    "SELECT doc_id FROM documents_registry WHERE word_set IS NULL"
).fetchall()
if _null_docs:
    print(f"Backfilling word_set for {len(_null_docs)} existing document(s)...")
    for (doc_id,) in _null_docs:
        rows = _cur.execute(
            "SELECT text_content FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",)
        ).fetchall()
        if rows:
            combined_text = " ".join(r[0] for r in rows if r[0])
            words = re.findall(r'[a-z]{3,}', combined_text.lower())
            word_set_str = ",".join(sorted(set(words)))
            _cur.execute(
                "UPDATE documents_registry SET word_set = ? WHERE doc_id = ?",
                (word_set_str, doc_id)
            )
    conn.commit()
    print("  Backfill complete.")

_cur.close()

# ── DB Helpers ───────────────────────────────
def db_fetchall(sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    return cur.fetchall()

def db_fetchone(sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    return cur.fetchone()

def db_execute(sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    conn.commit()

def db_executemany(sql, records):
    cur = conn.cursor()
    cur.executemany(sql, records)
    conn.commit()


# ── AI Models ────────────────────────────────
print("Loading FastEmbed...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank...")
ranker = Ranker()

print("Connecting to local Phi-3.5...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=3)

# ── Chroma — Format-Separated Collections ────
# PDF aur DOCX ke alag-alag collections.
# Isse cross-format page-count confusion khatam:
#   abc.pdf  → collection "pdf_docs"
#   abc.docx → collection "docx_docs"
# Query pe dono collections search hoti hain simultaneously.
CHROMA_DIR  = "chroma_db"
chroma_pdf  = Chroma(
    persist_directory=CHROMA_DIR,
    collection_name="pdf_docs",
    embedding_function=embedder,
)
chroma_docx = Chroma(
    persist_directory=CHROMA_DIR,
    collection_name="docx_docs",
    embedding_function=embedder,
)

def get_chroma(fmt: str) -> Chroma:
    return chroma_pdf if fmt == "pdf" else chroma_docx

# ── FAISS Semantic Cache ──────────────────────
FAISS_DIMENSION  = 384
FAISS_CACHE_FILE = "faiss_cache.index"
CACHE_TEXTS_FILE = "cache_texts.pkl"

if os.path.exists(FAISS_CACHE_FILE) and os.path.exists(CACHE_TEXTS_FILE):
    print("Loading FAISS cache from disk...")
    faiss_index = faiss.read_index(FAISS_CACHE_FILE)
    with open(CACHE_TEXTS_FILE, "rb") as f:
        cache_texts = pickle.load(f)
    print(f"  Loaded {faiss_index.ntotal} cached answers.")
else:
    print("No FAISS cache found, starting fresh.")
    faiss_index = faiss.IndexFlatL2(FAISS_DIMENSION)
    cache_texts = {}


# ─────────────────────────────────────────────
# SECTION 2: UTILITY FUNCTIONS
# ─────────────────────────────────────────────

def compute_file_hash(path: str) -> str:
    """SHA-256 of raw bytes — byte-exact duplicate detection."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_clean_words(pages) -> set:
    """
    Normalized word set — format-agnostic.
    Strips numbers, punctuation, PDF header/footer noise.
    Min 3 chars to filter out 'of', 'is', page numbers etc.
    """
    combined = " ".join(p.page_content for p in pages if p.page_content)
    words = re.findall(r'[a-z]{3,}', combined.lower())
    return set(words)


def compute_text_hash(word_set: set) -> str:
    """SHA-256 of sorted word set — fast exact-match within same format."""
    canonical = " ".join(sorted(word_set))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def jaccard_similarity(set_a: set, set_b: set) -> float:
    """Jaccard similarity. 1.0 = identical, 0.0 = no overlap."""
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def load_docx_pages(path: str) -> list:
    """
    Load DOCX as LangChain Document list using python-docx directly.
    Docx2txtLoader merges everything into 1 page — bad for RAG.
    python-docx gives clean paragraph access, no metadata noise.
    Tables extracted too. Grouped ~50 paragraphs per logical page.
    """
    doc = python_docx.Document(path)
    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]

    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(
                cell.text.strip() for cell in row.cells if cell.text.strip()
            )
            if row_text:
                paragraphs.append(row_text)

    PARAS_PER_PAGE = 50
    pages = []
    for i in range(0, max(len(paragraphs), 1), PARAS_PER_PAGE):
        chunk = "\n".join(paragraphs[i:i + PARAS_PER_PAGE])
        if chunk.strip():
            pages.append(Document(page_content=chunk))

    return pages or [Document(page_content="\n".join(paragraphs))]


def _delete_document_data(doc_id: str, file_format: str):
    """
    Atomically removes document from SQLite + correct Chroma collection.
    file_format pass karna zaroori — sahi collection se delete ho.
    """
    db_execute("DELETE FROM documents_registry WHERE doc_id = ?", (doc_id,))
    db_execute("DELETE FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",))
    get_chroma(file_format).delete(where={"doc_id": doc_id})


# ─────────────────────────────────────────────
# SECTION 3: FASTAPI APP
# ─────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    print("Shutting down: saving FAISS cache...")
    faiss.write_index(faiss_index, FAISS_CACHE_FILE)
    with open(CACHE_TEXTS_FILE, "wb") as f:
        pickle.dump(cache_texts, f)
    conn.commit()
    conn.close()
    print("Shutdown complete.")

app = FastAPI(
    title="OmniDoc-AI v2.2",
    version="2.2",
    description="""
**Enterprise-Ready Local RAG Engine for Document Intelligence.**

### Upload Rules:
| Scenario | Result |
|---|---|
| Byte-identical file | ❌ Blocked |
| Same format + same content (renamed) | ❌ Blocked |
| Same format + updated content | ✅ Auto-replaces old version |
| Different format (PDF vs DOCX) | ✅ Separate document — no conflict |
| New file | ✅ Indexed |

> PDF aur DOCX alag-alag indexed hote hain. Query dono mein search karta hai.
""",
    lifespan=lifespan,
)


# ─────────────────────────────────────────────
# SECTION 4: HEALTH CHECK
# ─────────────────────────────────────────────

@app.get("/health", summary="Health Check", tags=["System"])
async def health_check():
    total_docs = db_fetchone("SELECT COUNT(*) FROM documents_registry")[0]
    pdf_count  = db_fetchone(
        "SELECT COUNT(*) FROM documents_registry WHERE file_format = 'pdf'"
    )[0]
    docx_count = db_fetchone(
        "SELECT COUNT(*) FROM documents_registry WHERE file_format = 'docx'"
    )[0]
    return {
        "status":            "Engine Running. Ready for Data.",
        "indexed_documents": total_docs,
        "pdf_documents":     pdf_count,
        "docx_documents":    docx_count,
        "cached_answers":    faiss_index.ntotal,
    }


# ─────────────────────────────────────────────
# SECTION 5: UPLOAD — /upload
# ─────────────────────────────────────────────

EXACT_MATCH_THRESHOLD  = 0.97  # >= 97% same-format overlap → block (renamed file)
UPDATE_MATCH_THRESHOLD = 0.50  # 50-96% → updated version → auto-replace
# < 50% → new document entirely

@app.post(
    "/upload",
    summary="Upload & Index a Document",
    description="""
Upload a **PDF or DOCX** file.

**Format isolation:** PDF aur DOCX alag-alag Chroma collections mein store hote hain.
Cross-format comparison hota hi nahi — PDF sirf PDFs se compare hoga, DOCX sirf DOCXs se.

**Duplicate detection (same format ke andar):**
| Condition | Action |
|---|---|
| Byte-identical file | ❌ Blocked |
| ≥ 97% word overlap | ❌ Blocked (renamed file) |
| 50–96% word overlap | ✅ Auto-replaces old version |
| < 50% overlap | ✅ New document indexed |
""",
    tags=["Ingestion"],
)
async def upload_document(
    file: UploadFile = File(..., description="PDF or DOCX file to ingest."),
):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx"]:
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    file_format = ext.lstrip(".")   # "pdf" or "docx"
    doc_id      = str(uuid.uuid4())

    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        # ── 1. Byte-exact duplicate check ──────────────────────────────────
        file_hash        = compute_file_hash(tmp_path)
        existing_by_file = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash = ?",
            (file_hash,)
        )
        if existing_by_file:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"❌ Exact file already exists as '{existing_by_file[1]}' "
                    f"(id: {existing_by_file[0]})."
                )
            )

        # ── 2. Load pages ───────────────────────────────────────────────────
        pages = PyPDFLoader(tmp_path).load() if ext == ".pdf" else load_docx_pages(tmp_path)
        if not pages:
            raise HTTPException(status_code=422, detail="Document has no readable text.")

        # ── 3. Content duplicate detection — SAME FORMAT ONLY ───────────────
        #
        # Design: sirf same format ke docs se compare.
        # PDF ↔ DOCX comparison intentionally skip — alag collections hain,
        # page counts alag, metadata alag. Koi conflict possible nahi.

        incoming_words     = extract_clean_words(pages)
        incoming_text_hash = compute_text_hash(incoming_words)

        # Fast path: exact word-set hash match (same format, same/renamed content)
        existing_by_hash = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry "
            "WHERE text_hash = ? AND file_format = ?",
            (incoming_text_hash, file_format)
        )
        if existing_by_hash:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"❌ Identical {file_format.upper()} content already exists as "
                    f"'{existing_by_hash[1]}' (id: {existing_by_hash[0]}). "
                    "Possibly renamed file."
                )
            )

        # Slow path: Jaccard — sirf same format ke records
        same_format_docs = db_fetchall(
            "SELECT doc_id, filename, word_set FROM documents_registry "
            "WHERE file_format = ?",
            (file_format,)
        )

        best_match_id       = None
        best_match_filename = None
        best_similarity     = 0.0

        for existing_id, existing_filename, stored_word_set_str in same_format_docs:
            if not stored_word_set_str:
                continue
            stored_words = set(stored_word_set_str.split(","))
            sim = jaccard_similarity(incoming_words, stored_words)

            if sim >= EXACT_MATCH_THRESHOLD:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"❌ {file_format.upper()} content is {sim*100:.1f}% identical to "
                        f"'{existing_filename}' (id: {existing_id}). "
                        "Possibly renamed file."
                    )
                )

            if sim > best_similarity:
                best_similarity     = sim
                best_match_id       = existing_id
                best_match_filename = existing_filename

        # ── 4. Update or fresh index? ───────────────────────────────────────
        auto_replaced_id       = None
        auto_replaced_filename = None

        if best_similarity >= UPDATE_MATCH_THRESHOLD:
            auto_replaced_id       = best_match_id
            auto_replaced_filename = best_match_filename

        # ── 5. Chunk and prepare ────────────────────────────────────────────
        child_splitter = RecursiveCharacterTextSplitter(chunk_size=400, chunk_overlap=50)
        parent_records = []
        child_chunks   = []

        for i, page in enumerate(pages):
            parent_text = page.page_content.strip()
            if not parent_text:
                continue

            parent_id = f"{doc_id}_page_{i}"
            parent_records.append((parent_id, parent_text))

            child_docs = child_splitter.create_documents([parent_text])
            for child in child_docs:
                child.metadata = {
                    "parent_id":   parent_id,
                    "doc_id":      doc_id,
                    "doc_name":    file.filename,
                    "file_format": file_format,
                }
                child_chunks.append(child)

        # ── 6. Atomic replace → insert ──────────────────────────────────────
        if auto_replaced_id:
            _delete_document_data(auto_replaced_id, file_format)

        word_set_str = ",".join(sorted(incoming_words))

        db_execute(
            "INSERT INTO documents_registry "
            "(doc_id, filename, file_format, total_pages, file_hash, text_hash, word_set) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (doc_id, file.filename, file_format, len(pages),
             file_hash, incoming_text_hash, word_set_str),
        )
        if parent_records:
            db_executemany(
                "INSERT INTO parent_pages (id, text_content) VALUES (?, ?)", parent_records
            )
        if child_chunks:
            get_chroma(file_format).add_documents(child_chunks)

        # ── 7. Response ─────────────────────────────────────────────────────
        if auto_replaced_id:
            message = (
                f"✅ Updated {file_format.upper()} detected "
                f"({best_similarity*100:.1f}% overlap). "
                f"Old '{auto_replaced_filename}' replaced."
            )
        else:
            message = f"✅ {file_format.upper()} document successfully indexed."

        return {
            "message":                message,
            "document_id":            doc_id,
            "filename":               file.filename,
            "file_format":            file_format,
            "total_pages_saved":      len(parent_records),
            "auto_replaced_doc_id":   auto_replaced_id,
            "content_similarity_pct": f"{best_similarity*100:.1f}%" if auto_replaced_id else "N/A",
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing document: {str(e)}")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# ─────────────────────────────────────────────
# SECTION 6: QUERY — /query
# ─────────────────────────────────────────────

rag_prompt = ChatPromptTemplate.from_template("""
You are an expert technical assistant. Answer the user's question using ONLY the context provided below.
Do not hallucinate or use outside knowledge.

RULES:
1. If the context contains specific lists or bullet points related to the question, ALWAYS include them in your answer.
2. If the answer is not in the context, say so.

CONTEXT:
{context}

QUESTION:
{question}

ANSWER:
""")

class QueryRequest(BaseModel):
    question: str
    doc_id: Optional[str] = None

    class Config:
        json_schema_extra = {
            "example": {
                "question": "What are the key findings in chapter 3?",
                "doc_id": "optional — leave blank to search all documents",
            }
        }

@app.post("/query", summary="Ask the AI a question", tags=["Query"])
async def query_documents(req: QueryRequest):
    try:
        raw_q_vector   = embedder.embed_query(req.question)
        faiss_q_vector = np.array([raw_q_vector], dtype=np.float32)

        # ── FAST PATH: Semantic Cache ───────────────────────────────────────
        if faiss_index.ntotal > 0:
            distances, indices = faiss_index.search(faiss_q_vector, k=1)
            if distances[0][0] < 0.15:
                matched_id = int(indices[0][0])
                return {
                    "answer":               cache_texts[matched_id],
                    "source":               "FAISS Semantic Cache ⚡",
                    "latency_optimization": "Saved ~5-10 seconds of LLM compute",
                }

        # ── DEEP PATH: Both collections → merge → rerank → generate ─────────
        search_kwargs = {"k": 8}  # 8 from each = 16 total for reranker
        if req.doc_id:
            search_kwargs["filter"] = {"doc_id": req.doc_id}

        pdf_chunks  = chroma_pdf.similarity_search(req.question,  **search_kwargs)
        docx_chunks = chroma_docx.similarity_search(req.question, **search_kwargs)
        all_chunks  = pdf_chunks + docx_chunks

        if not all_chunks:
            return {"answer": "No relevant documents found in the database.", "source": "None"}

        passages = [
            {"id": str(i), "text": chunk.page_content, "meta": chunk.metadata}
            for i, chunk in enumerate(all_chunks)
        ]
        reranked   = ranker.rerank(RerankRequest(query=req.question, passages=passages))
        top_chunks = reranked[:3]

        # Smart context window: 300 chars around each matched chunk
        full_context = ""
        for chunk in top_chunks:
            p_id   = chunk['meta']['parent_id']
            c_text = chunk['text']
            result = db_fetchone(
                "SELECT text_content FROM parent_pages WHERE id = ?", (p_id,)
            )
            if result:
                parent_text = result[0]
                pos = parent_text.find(c_text[:80])
                if pos != -1:
                    start   = max(0, pos - 300)
                    end     = min(len(parent_text), pos + len(c_text) + 300)
                    snippet = parent_text[start:end]
                else:
                    snippet = c_text
                full_context += f"\n\n--- Source: {p_id} ---\n{snippet}"

        chain        = rag_prompt | llm
        final_answer = await chain.ainvoke({"context": full_context, "question": req.question})

        new_id = faiss_index.ntotal
        faiss_index.add(faiss_q_vector)
        cache_texts[new_id] = final_answer.content

        return {
            "answer":       final_answer.content,
            "source":       "Phi-3.5 (Smart Window Context)",
            "parents_used": list(set(c['meta']['parent_id'] for c in top_chunks)),
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Query failed: {str(e)}")


# ─────────────────────────────────────────────
# SECTION 7: DOCUMENT MANAGEMENT
# ─────────────────────────────────────────────

@app.get("/documents", summary="List All Indexed Documents", tags=["Management"])
async def list_documents():
    try:
        total = db_fetchone("SELECT COUNT(*) FROM documents_registry")[0]
        rows  = db_fetchall(
            "SELECT doc_id, filename, file_format, total_pages, upload_time "
            "FROM documents_registry ORDER BY upload_time DESC"
        )
        documents = []
        for r in rows:
            doc_id, filename, fmt, total_pages, uploaded_at = r
            fmt = fmt or "pdf"
            try:
                chroma_count = len(
                    get_chroma(fmt).get(where={"doc_id": doc_id})["ids"]
                )
            except Exception:
                chroma_count = -1
            documents.append({
                "document_id":    doc_id,
                "filename":       filename,
                "file_format":    fmt,
                "total_pages":    total_pages,
                "uploaded_at":    uploaded_at,
                "indexed_chunks": chroma_count,
            })
        return {"total_documents": total, "documents": documents}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")


@app.delete(
    "/documents/{doc_id}",
    summary="Delete a Document",
    description="Permanently removes a document and all its vectors. **Irreversible.**",
    tags=["Management"],
)
async def delete_document(
    doc_id: str = Path(..., description="The unique document ID to delete."),
):
    try:
        doc = db_fetchone(
            "SELECT filename, file_format FROM documents_registry WHERE doc_id = ?",
            (doc_id,)
        )
        if not doc:
            raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")
        filename, file_format = doc
        _delete_document_data(doc_id, file_format or "pdf")
        return {
            "message":        f"✅ Document '{filename}' permanently removed.",
            "deleted_doc_id": doc_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Deletion failed: {str(e)}")


# ─────────────────────────────────────────────
# SECTION 8: CACHE MANAGEMENT
# ─────────────────────────────────────────────

@app.delete(
    "/cache",
    summary="Clear Semantic Cache",
    description="Wipes the in-memory FAISS semantic cache. Useful after bulk document updates.",
    tags=["System"],
)
async def clear_cache():
    global faiss_index, cache_texts
    faiss_index = faiss.IndexFlatL2(FAISS_DIMENSION)
    cache_texts = {}
    return {"message": "✅ Semantic cache cleared.", "cached_answers": 0}