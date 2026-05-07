# OmniDoc-AI ⌘
### An Enterprise-Ready, Fully Local Document Intelligence & RAG Engine

OmniDoc-AI is a privacy-first, hardware-optimized Retrieval-Augmented Generation (RAG) engine. It seamlessly ingests **PDF and DOCX documents**, utilizes a high-precision Parent-Child retrieval strategy, and delivers fast, grounded answers via a sleek futuristic dashboard. Powered entirely by **Open-Source-LLM's and (FAISS + ChromaDB)**, it ensures your data never leaves your machine—no cloud APIs, no data leaks, absolute privacy.

---

## 🚀 Key Features

- **Fully Local Stack** — Powered by local embeddings (`BAAI/bge-small-en-v1.5`) and local LLMs (Phi-3.5 via Ollama). Your data never leaves your machine.
- **Ultra-Fast Semantic Cache** — FAISS caches previous answers. Queries with >85% semantic similarity bypass the LLM entirely and respond in **milliseconds**.
- **RAM-Safe Streaming** — Large PDFs are streamed to disk in chunks, capping RAM usage at ~10MB regardless of file size.
- **Smart Context Squeeze** — FlashRank reranks retrieved chunks, then extracts a precise ±300 character window from the parent page — giving the LLM focused context without bloating the context window.
- **SSD-Friendly Design** — FAISS disk writes are grouped to app lifespan events (startup/shutdown) to prevent unnecessary SSD wear from per-query writes.
- **Futuristic Nexus-style Dashboard** — A sleek, premium Streamlit interface for seamless document interaction.

- **Sidebar Telemetry** — Real-time health monitoring of all backend engines (Embedder, Reranker, LLM, DB) directly in the UI.

- **Multi-Format Vectorization** — Native support for both PDF and DOCX, stored in isolated vector collections to prevent data collision.

- **Thread-Safe Reliability** — SQLite with custom locking mechanism for safe concurrent operations and atomic FAISS cache synchronization.
---

## ⚙️ How It Works

### Ingestion (`POST /upload`)
1. PDF is uploaded and temporarily saved via RAM-safe streaming.
2. LangChain extracts text and splits it into 400-character **child chunks**.
3. Full page text is stored in **SQLite** (Parent Store).
4. Child chunks are vectorized and stored in **ChromaDB** (Vector Store).

### Querying (`POST /query`)
```
Question
   │
   ▼
[Layer 1] FAISS Semantic Cache ──── HIT ──▶ Return cached answer instantly ⚡
   │
  MISS
   │
   ▼
[Layer 2] ChromaDB → Top 15 relevant chunks (Broad Net)
   │
   ▼
[Layer 3] FlashRank → Filters down to Top 3 (Strict Teacher)
   │
   ▼
[Layer 4] SQLite → Fetches expanded parent page window (Smart Context Squeeze)
   │
   ▼
[Layer 5] Phi-3.5 → Generates answer → Cached in FAISS for next time
```

---

## 🛠️ Tech Stack

| Component | Technology |
|---|---|
| API Framework | FastAPI + Uvicorn |
| Parent Text Store | SQLite |
| Vector Store | ChromaDB |
| Semantic Cache | FAISS (CPU) |
| Embeddings | FastEmbed (`BAAI/bge-small-en-v1.5`) |
| LLM Engine | ChatOllama (Phi-3.5) |
| Reranker | FlashRank |

---

## 💻 Installation & Setup

### Prerequisites
- Python 3.9+ installed
- [Ollama](https://ollama.com) installed and running locally
- Pull the required model:

```bash
ollama run phi3.5
```

### Quick Start

**1. Clone the repository**

```bash
git clone https://github.com/Jai0406/OmniDoc-AI.git
cd OmniDoc-AI
```

**2. Create a virtual environment**

Windows:
```cmd
python -m venv myvenv
myvenv\Scripts\activate
```

Mac/Linux:
```bash
python3 -m venv myvenv
source myvenv/bin/activate
```

**3. Install dependencies**

```bash
pip install -r requirements.txt
```

**4. Launch the OmniDoc Engine**

```bash
python run.py
```

**5. Access the Platform**

```
http://localhost:8000/docs
```
```
http://localhost:8501
```

---

## 📂 Project Structure

```
OmniDoc-AI/
│
├── run.py                # System Orchestrator (Launches Backend & UI together)
├── app.py                # Futuristic Streamlit Dashboard (Frontend)
├── main.py               # Core FastAPI Engine (RAG Pipeline & API)
├── requirements.txt      # Python dependencies
│
├── document_store.db     # SQLite — Thread-safe Document Registry & Parent Store
├── chroma_db/            # ChromaDB — Isolated PDF/DOCX child vector chunks
├── faiss_cache.index     # FAISS — Semantic Memory Index
└── cache_texts.pkl       # Pickled Cache — Linked search results
```

---

## 🎛️ Customization

OmniDoc-AI is fully modular. Swap components in `main.py` to match your hardware.

### LLM Engine (via Ollama)

| Hardware Tier | Recommended Model |
|---|---|
| Low-End (Default) | `phi3.5` or `qwen2.5:0.5b` |
| Mid-Range | `llama3.2:3b` or `gemma2:2b` |
| High-End | `llama3.1:8b` or `mistral` |

### Embeddings

| Option | Model | Notes |
|---|---|---|
| Default | `BAAI/bge-small-en-v1.5` (FastEmbed) | Optimized for fast CPU execution |
| Alternative | `nomic-embed-text` (OllamaEmbeddings) | Keeps entire pipeline under Ollama |

### Reranker

| Option | Notes |
|---|---|
| Default | `FlashRank` — ultra-lightweight, CPU-optimized |
| Alternative | `ms-marco-MiniLM-L-6-v2` via FlashRank for better precision |
| GPU Option | `CrossEncoder` from `sentence-transformers` |

---

## 📡 API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Health check — returns engine status and cache count |
| `POST` | `/upload` | Upload and index a PDF document |
| `POST` | `/query` | Ask a question (optionally filter by `doc_id`) |
| `GET` | `/documents` | List all uploaded documents |
| `DELETE` | `/documents/{doc_id}` | Permanently delete a document and all its vectors |
| `DELETE` | `/cache` | Manually clears the FAISS Semantic Cache (Memory Matrix) |

---


Leave `doc_id` empty to search across all uploaded documents.

---

## ⚡ Performance Notes

- First query on a new question: ~1.5–3 min (local CPU inference)
- Repeated / similar questions: **<1 second** (FAISS cache hit)
- RAM usage: ~75–80% on 16GB systems during inference
- Tested on: Intel i5, 16GB RAM, Windows 11
- Selecting a specific "Target Node" (doc_id) reduces search latency by ~40% by bypassing global collection scans.
- run.py health-polling ensures 100% engine readiness before UI launch, preventing "Engine Offline" race conditions.
- Dual-collection architecture (PDF/DOCX) ensures zero cross-format interference and maintains retrieval precision as the DB grows.

---

*Developed by [@Jai0406](https://github.com/Jai0406)*