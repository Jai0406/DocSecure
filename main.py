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
from fastapi import FastAPI, UploadFile, File, HTTPException, Query, Path, Form
from typing import Optional
from pydantic import BaseModel

# LangChain & Document Processing
from langchain_community.document_loaders import PyPDFLoader, Docx2txtLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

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

_init_cursor = conn.cursor()

# ── SAFE SCHEMA MIGRATION ────────────────────
# Step 1: Create table with base columns if it doesn't exist at all
_init_cursor.execute("""
    CREATE TABLE IF NOT EXISTS documents_registry (
        doc_id       TEXT PRIMARY KEY,
        filename     TEXT,
        total_pages  INTEGER,
        upload_time  DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
conn.commit()

# Step 2: Add file_hash and text_hash columns if they don't exist yet
# This is the FIX for "no such column: file_hash" on existing DBs
_existing_cols = [
    row[1] for row in _init_cursor.execute("PRAGMA table_info(documents_registry)").fetchall()
]
if "file_hash" not in _existing_cols:
    _init_cursor.execute("ALTER TABLE documents_registry ADD COLUMN file_hash TEXT")
    conn.commit()
if "text_hash" not in _existing_cols:
    _init_cursor.execute("ALTER TABLE documents_registry ADD COLUMN text_hash TEXT")
    conn.commit()

# Add UNIQUE indexes separately (they can't be added via ALTER COLUMN)
# IF NOT EXISTS prevents error on re-runs
_init_cursor.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS idx_file_hash ON documents_registry(file_hash)
    WHERE file_hash IS NOT NULL
""")
_init_cursor.execute("""
    CREATE UNIQUE INDEX IF NOT EXISTS idx_text_hash ON documents_registry(text_hash)
    WHERE text_hash IS NOT NULL
""")
conn.commit()

# parent_pages table
_init_cursor.execute("""
    CREATE TABLE IF NOT EXISTS parent_pages (
        id           TEXT PRIMARY KEY,
        text_content TEXT
    )
""")
conn.commit()
_init_cursor.close()

# ── Safe DB helpers ──────────────────────────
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


# ── AI Models ───────────────────────────────
print("Loading FastEmbed...")
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank...")
ranker = Ranker()

print("Connecting to local Phi-3.5...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=3)

# ── Chroma Vector DB ─────────────────────────
CHROMA_DIR = "chroma_db"
chroma_vs = Chroma(persist_directory=CHROMA_DIR, embedding_function=embedder)

# ── FAISS Semantic Cache ─────────────────────
FAISS_DIMENSION   = 384
FAISS_CACHE_FILE  = "faiss_cache.index"
CACHE_TEXTS_FILE  = "cache_texts.pkl"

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


# ── Clean Helper for Deletion ────────────────
def _delete_document_data(doc_id: str):
    """Deletes a document atomically from SQLite and Chroma."""
    db_execute("DELETE FROM documents_registry WHERE doc_id = ?", (doc_id,))
    db_execute("DELETE FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",))
    chroma_vs.delete(where={"doc_id": doc_id})


# ── Utility: content hashing ─────────────────

def compute_file_hash(path: str) -> str:
    """SHA-256 of raw bytes — catches exact re-uploads regardless of filename."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_text_hash(pages) -> str:
    """
    Format-agnostic content fingerprint.

    Strategy: strip everything except lowercase a-z letters.
    This kills PDF page-number metadata injected by PyPDFLoader,
    punctuation differences, whitespace — so abc.pdf and abc.docx
    (same content) produce the same hash. Also catches renamed files.
    """
    combined = " ".join(p.page_content for p in pages if p.page_content)
    clean_text = re.sub(r'[^a-z]', '', combined.lower())
    return hashlib.sha256(clean_text.encode("utf-8")).hexdigest()


def _is_valid_uuid(value: str) -> bool:
    """Returns True only if value is a real UUID4 string (not Swagger's 'string' default)."""
    try:
        uuid.UUID(value, version=4)
        return True
    except (ValueError, AttributeError):
        return False


# ─────────────────────────────────────────────
# SECTION 2: FASTAPI APP INIT
# ─────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    print("Shutting down: saving FAISS cache and closing DB...")
    faiss.write_index(faiss_index, FAISS_CACHE_FILE)
    with open(CACHE_TEXTS_FILE, "wb") as f:
        pickle.dump(cache_texts, f)
    conn.commit()
    conn.close()
    print("Shutdown complete.")

app = FastAPI(
    title="OmniDoc-AI v2.0",
    version="2.0",
    description="""
An Enterprise-Ready Local RAG Engine for Document Intelligence.

* **Smart Ingestion:** Upload PDF/DOCX files.
* **Intelligent Versioning:** Automatically detects and blocks exact re-uploads or format conversions (e.g., PDF to DOCX with same content). Silently replaces older versions with newer ones.
* **Precision Querying:** Powered by FAISS semantic caching, parent-document retrieval, and FlashRank reranking for hallucination-free answers.
""",
    lifespan=lifespan,
)
# ─────────────────────────────────────────────
# SECTION 3: HEALTH CHECK
# ─────────────────────────────────────────────

@app.get(
    "/health",
    summary="Health Check",
    description="Verify that the API server is running. Returns total indexed documents and FAISS cache size.",
    tags=["System"],
    response_description="Server status and cache statistics.",
)
async def health_check():
    total_docs = db_fetchone("SELECT COUNT(*) FROM documents_registry")[0]
    return {
        "status": "Engine Running. Ready for Data.",
        "indexed_documents": total_docs,
        "cached_answers": faiss_index.ntotal,
    }


# ─────────────────────────────────────────────
# SECTION 4: INGESTION — /upload
# ─────────────────────────────────────────────

@app.post(
    "/upload",
    summary="Upload & Index a Document (Auto-Upsert Enabled)",
    description="""
Upload a PDF or DOCX file. The system handles all duplicate scenarios automatically:

- **Exact same file** → blocked with 409  
- **Same content, different format/name** → blocked with 409  
- **Updated version of existing doc** → old version auto-deleted, new version indexed  

> ℹ️ The `replace_doc_id` field is **optional and rarely needed** — auto-upsert handles updates automatically. Leave it blank unless you need to force-replace a specific document by ID.
""",
    tags=["Ingestion"],
)
async def upload_document(
    file: UploadFile = File(..., description="PDF or DOCX file to ingest."),
    replace_doc_id: Optional[str] = Query(
    default=None,
    description="Leave blank in order to upload new file"
),
):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx"]:
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    # ── FIX: Swagger UI injects the literal string "string" as default ──
    # Treat any non-UUID value as "not provided" to prevent false 404s
    if replace_doc_id is not None and not _is_valid_uuid(replace_doc_id):
        replace_doc_id = None

    # ── 1. Verify replace_doc_id exists early (only if explicitly provided) ──
    if replace_doc_id:
        old_doc = db_fetchone(
            "SELECT filename FROM documents_registry WHERE doc_id = ?", (replace_doc_id,)
        )
        if not old_doc:
            raise HTTPException(
                status_code=404,
                detail=f"Cannot replace: Document '{replace_doc_id}' not found."
            )

    doc_id = str(uuid.uuid4())

    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        # ── 2. Compute file-level hash (byte-exact duplicate check) ──
        file_hash = compute_file_hash(tmp_path)

        existing_by_file = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash = ? AND doc_id != ?",
            (file_hash, replace_doc_id or "")
        )
        if existing_by_file:
            raise HTTPException(
                status_code=409,
                detail=f"❌ Exact file already exists as '{existing_by_file[1]}' (id: {existing_by_file[0]})."
            )

        # ── 3. Load document pages ──
        if ext == ".pdf":
            pages = PyPDFLoader(tmp_path).load()
        else:
            pages = Docx2txtLoader(tmp_path).load()

        if not pages:
            raise HTTPException(status_code=422, detail="Document has no readable text.")

        # ── 4. Compute text hash (cross-format / renamed-file duplicate check) ──
        text_hash = compute_text_hash(pages)

        existing_by_text = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE text_hash = ? AND doc_id != ?",
            (text_hash, replace_doc_id or "")
        )
        if existing_by_text:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"❌ Identical content already exists as '{existing_by_text[1]}' "
                    f"(id: {existing_by_text[0]}). "
                    "Same content was detected regardless of filename or format."
                )
            )

        # ── 5. AUTO-UPSERT: Detect if this is an updated version of an existing doc ──
        #
        # Strategy: compare base filename (strip extension) against all existing docs.
        # If a match is found AND content is different (text_hash didn't match above),
        # treat it as an update — auto-delete the old version and replace it.
        #
        # This covers: "report_v1.pdf" → "report_v2.pdf", or "report.pdf" → "report.docx" (updated).
        auto_replaced_doc_id = None
        auto_replaced_filename = None

        if not replace_doc_id:
            incoming_base = os.path.splitext(file.filename)[0].lower().strip()
            all_docs = db_fetchall("SELECT doc_id, filename FROM documents_registry")

            for existing_doc_id, existing_filename in all_docs:
                existing_base = os.path.splitext(existing_filename)[0].lower().strip()
                if incoming_base == existing_base:
                    # Same base name, different content → it's an updated version
                    auto_replaced_doc_id = existing_doc_id
                    auto_replaced_filename = existing_filename
                    break

        # Resolve final replace target: explicit > auto-detected
        final_replace_id = replace_doc_id or auto_replaced_doc_id

        # ── 6. Chunk and prepare for indexing ──
        child_splitter = RecursiveCharacterTextSplitter(chunk_size=400, chunk_overlap=50)
        parent_records = []
        child_chunks_to_insert = []

        for i, page in enumerate(pages):
            parent_text = page.page_content.strip()
            if not parent_text:
                continue

            parent_id = f"{doc_id}_page_{i}"
            parent_records.append((parent_id, parent_text))

            child_docs = child_splitter.create_documents([parent_text])
            for child in child_docs:
                child.metadata = {
                    "parent_id": parent_id,
                    "doc_id": doc_id,
                    "doc_name": file.filename,
                }
                child_chunks_to_insert.append(child)

        # ── 7. ATOMIC REPLACE: Delete old data just before inserting new ──
        if final_replace_id:
            _delete_document_data(final_replace_id)

        # ── 8. Bulk DB insertions ──
        db_execute(
            "INSERT INTO documents_registry (doc_id, filename, total_pages, file_hash, text_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (doc_id, file.filename, len(pages), file_hash, text_hash),
        )
        if parent_records:
            db_executemany(
                "INSERT INTO parent_pages (id, text_content) VALUES (?, ?)", parent_records
            )
        if child_chunks_to_insert:
            chroma_vs.add_documents(child_chunks_to_insert)

        # ── 9. Build response message ──
        if replace_doc_id:
            message = "✅ Document successfully replaced (manual)."
        elif auto_replaced_doc_id:
            message = (
                f"✅ Updated version detected. Old file '{auto_replaced_filename}' "
                "was automatically replaced."
            )
        else:
            message = "✅ Document successfully indexed."

        return {
            "message": message,
            "document_id": doc_id,
            "filename": file.filename,
            "total_pages_saved": len(parent_records),
            "auto_replaced_old_doc_id": auto_replaced_doc_id,
            "manual_replaced_doc_id": replace_doc_id,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing document: {str(e)}")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# ─────────────────────────────────────────────
# SECTION 5: QUERY — /query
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
                "doc_id": "optional — leave blank to search all documents",}}


# ─────────────────────────────────────────────
# SECTION 4: INGESTION — /upload
# ─────────────────────────────────────────────

@app.post(
    "/upload",
    summary="Upload & Index a Document (Auto-Upsert Enabled)",
    description="""
Upload a PDF or DOCX file. The system handles all duplicate scenarios automatically:

- **Exact same file** → blocked with 409  
- **Same content, different format/name** → blocked with 409  
- **Updated version of existing doc** → old version auto-deleted, new version indexed  
""",
    tags=["Ingestion"],
)
async def upload_document(
    file: UploadFile = File(..., description="PDF or DOCX file to ingest.")
):
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx"]:
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    doc_id = str(uuid.uuid4())

    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        # ── 1. Compute file-level hash (byte-exact duplicate check) ──
        file_hash = compute_file_hash(tmp_path)

        existing_by_file = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE file_hash = ?",
            (file_hash,)
        )
        if existing_by_file:
            raise HTTPException(
                status_code=409,
                detail=f"❌ Exact file already exists as '{existing_by_file[1]}' (id: {existing_by_file[0]}).")

        # ── 2. Load document pages ──
        if ext == ".pdf":
            pages = PyPDFLoader(tmp_path).load()
        else:
            pages = Docx2txtLoader(tmp_path).load()

        if not pages:
            raise HTTPException(status_code=422, detail="Document has no readable text.")

        # ── 3. Compute text hash (cross-format / renamed-file duplicate check) ──
        text_hash = compute_text_hash(pages)

        existing_by_text = db_fetchone(
            "SELECT doc_id, filename FROM documents_registry WHERE text_hash = ?",
            (text_hash,)
        )
        if existing_by_text:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"❌ Identical content already exists as '{existing_by_text[1]}' "
                    f"(id: {existing_by_text[0]}). "
                    "Same content was detected regardless of filename or format."
                ))

        # ── 4. AUTO-UPSERT: Detect if this is an updated version of an existing doc ──
        auto_replaced_doc_id = None
        auto_replaced_filename = None

        incoming_base = os.path.splitext(file.filename)[0].lower().strip()
        all_docs = db_fetchall("SELECT doc_id, filename FROM documents_registry")

        for existing_doc_id, existing_filename in all_docs:
            existing_base = os.path.splitext(existing_filename)[0].lower().strip()
            if incoming_base == existing_base:
                # Same base name, different content → it's an updated version
                auto_replaced_doc_id = existing_doc_id
                auto_replaced_filename = existing_filename
                break

        final_replace_id = auto_replaced_doc_id

        # ── 5. Chunk and prepare for indexing ──
        child_splitter = RecursiveCharacterTextSplitter(chunk_size=400, chunk_overlap=50)
        parent_records = []
        child_chunks_to_insert = []

        for i, page in enumerate(pages):
            parent_text = page.page_content.strip()
            if not parent_text:
                continue

            parent_id = f"{doc_id}_page_{i}"
            parent_records.append((parent_id, parent_text))

            child_docs = child_splitter.create_documents([parent_text])
            for child in child_docs:
                child.metadata = {
                    "parent_id": parent_id,
                    "doc_id": doc_id,
                    "doc_name": file.filename,}
                child_chunks_to_insert.append(child)

        # ── 6. ATOMIC REPLACE: Delete old data just before inserting new ──
        if final_replace_id:
            _delete_document_data(final_replace_id)

        # ── 7. Bulk DB insertions ──
        db_execute(
            "INSERT INTO documents_registry (doc_id, filename, total_pages, file_hash, text_hash) "
            "VALUES (?, ?, ?, ?, ?)",
            (doc_id, file.filename, len(pages), file_hash, text_hash),)
        if parent_records:
            db_executemany(
                "INSERT INTO parent_pages (id, text_content) VALUES (?, ?)", parent_records)
        if child_chunks_to_insert:
            chroma_vs.add_documents(child_chunks_to_insert)

        # ── 8. Build response message ──
        if auto_replaced_doc_id:
            message = (
                f"✅ Updated version detected. Old file '{auto_replaced_filename}' "
                "was automatically replaced.")
        else:
            message = "✅ Document successfully indexed."

        return {
            "message": message,
            "document_id": doc_id,
            "filename": file.filename,
            "total_pages_saved": len(parent_records),
            "auto_replaced_old_doc_id": auto_replaced_doc_id}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing document: {str(e)}")
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

# ─────────────────────────────────────────────
# SECTION 5: THE CORE BRAIN (/query)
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

@app.post("/query", summary="Ask the AI a question", tags=["Query"])
async def query_documents(req: QueryRequest):
    try:
        # STEP 1: Question ko vector me convert karo
        raw_q_vector = embedder.embed_query(req.question)
        faiss_q_vector = np.array([raw_q_vector], dtype=np.float32)

        # ==========================================
        # LAYER 2: FAST PATH — Semantic Cache Check
        # ==========================================
        if faiss_index.ntotal > 0:
            distances, indices = faiss_index.search(faiss_q_vector, k=1)

            # L2 < 0.15 = 85%+ semantic match, direct answer do
            if distances[0][0] < 0.15:
                matched_id = int(indices[0][0])
                return {
                    "answer": cache_texts[matched_id],
                    "source": "FAISS Semantic Cache ⚡",
                    "latency_optimization": "Saved ~5-10 seconds of LLM compute"
                }

        # ==========================================
        # LAYER 3: DEEP PATH — Retrieval & Generation
        # ==========================================

        if req.doc_id:
            child_chunks = chroma_vs.similarity_search(
                req.question,
                k=15,
                filter={"doc_id": req.doc_id}
            )
        else:
            child_chunks = chroma_vs.similarity_search(req.question, k=15)

        if not child_chunks:
            return {"answer": "No relevant documents found in the database.", "source": "None"}

        # 2. Strict Teacher: FlashRank se top 3 filter
        passages = [
            {"id": str(i), "text": chunk.page_content, "meta": chunk.metadata}
            for i, chunk in enumerate(child_chunks)]
        
        rerank_req = RerankRequest(query=req.question, passages=passages)
        reranked_results = ranker.rerank(rerank_req)
        top_3_chunks = reranked_results[:3]

        # 3. Context Assembly: Smart Context Squeeze (Sentence Windowing)
        full_context = ""

        for chunk in top_3_chunks:
            p_id = chunk['meta']['parent_id']
            chunk_text = chunk['text']

            result = db_fetchone(
                "SELECT text_content FROM parent_pages WHERE id = ?", (p_id,))

            if result:
                parent_text = result[0]
                pos = parent_text.find(chunk_text[:80])

                if pos != -1:
                    start = max(0, pos - 300)
                    end = min(len(parent_text), pos + len(chunk_text) + 300)
                    snippet = parent_text[start:end]
                else:
                    snippet = chunk_text  # Fallback if strict string match fails

                full_context += f"\n\n--- Source: {p_id} ---\n{snippet}"

        # 4. Async LLM Generation (server block nahi karega)
        chain = rag_prompt | llm
        final_answer = await chain.ainvoke({
            "context": full_context,
            "question": req.question})

        # 5. Cache me save karo — RAM me only
        # FIX: Disk write yahan se hata diya — lifespan shutdown pe hoga (SSD wear fix)
        new_cache_id = faiss_index.ntotal
        faiss_index.add(faiss_q_vector)
        cache_texts[new_cache_id] = final_answer.content

        return {
            "answer": final_answer.content,
            "source": "Phi-3.5 Generation (Smart Window Context)",
            "parents_used": list(set([chunk['meta']['parent_id'] for chunk in top_3_chunks]))}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Query failed: {str(e)}")

# ─────────────────────────────────────────────
# SECTION 6: DOCUMENT MANAGEMENT
# ─────────────────────────────────────────────

@app.get(
    "/documents",
    summary="List All Indexed Documents",
    description="Retrieves a complete registry of all documents actively stored and indexed in the database, including their vector chunk counts.",
    tags=["Management"],
    response_description="Total count and a list of document metadata records.",
)
async def list_documents():
    try:
        total = db_fetchone("SELECT COUNT(*) FROM documents_registry")[0]
        
        # Database se saare docs nikal liye
        rows  = db_fetchall(
            "SELECT doc_id, filename, total_pages, upload_time FROM documents_registry "
            "ORDER BY upload_time DESC"
        )
        
        documents = []
        for r in rows:
            doc_id = r[0]
            try:
                chroma_count = len(chroma_vs.get(where={"doc_id": doc_id})["ids"])
            except Exception:
                chroma_count = -1
            
            documents.append({
                "document_id": doc_id,
                "filename": r[1],
                "total_pages": r[2],
                "uploaded_at": r[3],
                "indexed_chunks": chroma_count
            })

        return {
            "total_documents": total,
            "documents": documents,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")


@app.delete(
    "/documents/{doc_id}",
    summary="Delete a Document",
    description="""
Permanently removes a document and **all associated data** from every storage layer:

> ⚠️ This action is **irreversible**. The document must be re-uploaded to be queried again.
""",
    tags=["Management"],
    response_description="Confirmation message with the deleted document's filename.",
)
async def delete_document(
    doc_id: str = Path(..., description="The unique document ID to delete."),
):
    try:
        doc = db_fetchone(
            "SELECT filename FROM documents_registry WHERE doc_id = ?", (doc_id,)
        )
        if not doc:
            raise HTTPException(status_code=404, detail=f"Document '{doc_id}' not found.")

        _delete_document_data(doc_id)

        return {
            "message": f"✅ Document '{doc[0]}' and all its vectors have been permanently removed.",
            "deleted_doc_id": doc_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Deletion failed: {str(e)}")

# ─────────────────────────────────────────────
# SECTION 7: CACHE MANAGEMENT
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