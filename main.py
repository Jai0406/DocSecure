import os
import sqlite3
import uuid
import tempfile
import pickle
import numpy as np
import faiss

from contextlib import asynccontextmanager
from fastapi import FastAPI, UploadFile, File, HTTPException
from typing import Optional
from pydantic import BaseModel

# LangChain & Document Processing
from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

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

# 1. Setup SQLite (The Document Store for Parent Pages)
DB_FILE = "document_store.db"
conn = sqlite3.connect(DB_FILE, check_same_thread=False)

_init_cursor = conn.cursor()
_init_cursor.execute("""
    CREATE TABLE IF NOT EXISTS documents_registry (
        doc_id TEXT PRIMARY KEY,
        filename TEXT,
        total_pages INTEGER,
        upload_time DATETIME DEFAULT CURRENT_TIMESTAMP
    )
""")
_init_cursor.execute("""
    CREATE TABLE IF NOT EXISTS parent_pages (
        id TEXT PRIMARY KEY,
        text_content TEXT
    )
""")
conn.commit()
_init_cursor.close()

# --- Safe DB helpers (race condition fix: har call pe fresh cursor) ---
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


# 2. Setup AI Models
print("Loading FastEmbed...")
# FIX: threads=4 -> threads=2 (LLM ke 3 threads ke saath overlap avoid karne ke liye)
embedder = FastEmbedEmbeddings(model_name="BAAI/bge-small-en-v1.5", threads=2)

print("Loading FlashRank...")
ranker = Ranker()

print("Connecting to local Phi-3.5...")
llm = ChatOllama(model="phi3.5:latest", temperature=0.2, num_ctx=2048, num_thread=3)

# 3. Setup Chroma Vector DB
CHROMA_DIR = "chroma_db"
chroma_vs = Chroma(persist_directory=CHROMA_DIR, embedding_function=embedder)

# 4. Setup FAISS Semantic Cache
FAISS_DIMENSION = 384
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
# SECTION 2: FASTAPI APP INIT (with lifespan)
# ─────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    # --- Startup ---
    yield
    # --- Shutdown ---
    # FIX: FAISS cache sirf yahaan save hoga (pehle har query pe hota tha — SSD wear fix)
    print("Shutting down: saving FAISS cache and closing DB...")
    faiss.write_index(faiss_index, FAISS_CACHE_FILE)
    with open(CACHE_TEXTS_FILE, "wb") as f:
        pickle.dump(cache_texts, f)
    conn.commit()
    conn.close()
    print("Shutdown complete.")

app = FastAPI(title="Nexus RAG API", version="1.0", lifespan=lifespan)

class QueryRequest(BaseModel):
    question: str
    doc_id: Optional[str] = None

@app.get("/")
async def health_check():
    return {
        "status": "Engine Running. Ready for Data.",
        "cached_answers": faiss_index.ntotal}

# ─────────────────────────────────────────────
# SECTION 3: ENDPOINT 1 - /upload (The Ingestion Engine)
# ─────────────────────────────────────────────

@app.post("/upload", summary="Upload & Index Document", tags=["Ingestion"])
async def upload_document(file: UploadFile = File(...)):

    # 1. Validation (Support PDF & DOCX)
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in [".pdf", ".docx"]:
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are allowed.")

    doc_id = str(uuid.uuid4())

    # 2. RAM-Safe File Saving
    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    try:
        # 3. Dynamic Loader Selection
        if ext == ".pdf":
            pages = PyPDFLoader(tmp_path).load()
        else:
            pages = Docx2txtLoader(tmp_path).load()
            
        if not pages:
            raise HTTPException(status_code=422, detail="Document has no readable text.")

        # 4. Text Splitter
        child_splitter = RecursiveCharacterTextSplitter(chunk_size=400, chunk_overlap=50)

        # 5. Batch containers
        parent_records = []
        child_chunks_to_insert = []

        # 6. Extraction Loop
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
                    "doc_name": file.filename
                }
                child_chunks_to_insert.append(child)

        # 7. BULK INSERTIONS
        db_execute(
            "INSERT INTO documents_registry (doc_id, filename, total_pages) VALUES (?, ?, ?)",
            (doc_id, file.filename, len(pages))
        )

        if parent_records:
            db_executemany(
                "INSERT INTO parent_pages (id, text_content) VALUES (?, ?)",
                parent_records
            )

        if child_chunks_to_insert:
            chroma_vs.add_documents(child_chunks_to_insert)

        return {
            "message": "✅ Document successfully processed and indexed.",
            "document_id": doc_id,
            "filename": file.filename,
            "total_pages_saved": len(parent_records),
            "total_chunks_created": len(child_chunks_to_insert)
        }

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error processing document: {str(e)}")

    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# ─────────────────────────────────────────────
# SECTION 4: DOCUMENT MANAGEMENT ENDPOINTS
# ─────────────────────────────────────────────

@app.get("/documents", summary="List all uploaded PDFs", tags=["Management"])
async def list_documents():
    try:
        docs = db_fetchall(
            "SELECT doc_id, filename, total_pages, upload_time FROM documents_registry ORDER BY upload_time DESC"
        )
        response_data = [
            {
                "document_id": row[0],
                "filename": row[1],
                "total_pages": row[2],
                "uploaded_at": row[3]
            }
            for row in docs
        ]
        return {"total_documents": len(response_data), "documents": response_data}

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")


@app.delete("/documents/{doc_id}", summary="Delete a PDF completely", tags=["Management"])
async def delete_document(doc_id: str):
    try:
        doc = db_fetchone(
            "SELECT filename FROM documents_registry WHERE doc_id = ?", (doc_id,)
        )
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")

        db_execute("DELETE FROM documents_registry WHERE doc_id = ?", (doc_id,))
        db_execute("DELETE FROM parent_pages WHERE id LIKE ?", (f"{doc_id}_%",))
        chroma_vs.delete(where={"doc_id": doc_id})

        return {"message": f"✅ Document '{doc[0]}' and all its vectors have been completely removed."}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Deletion failed: {str(e)}")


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