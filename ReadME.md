# OmniDoc-AI 🧠⚡

An enterprise-ready, fully local Document Intelligence and Retrieval-Augmented Generation (RAG) engine. OmniDoc-AI is designed to be lean, privacy-first, and highly optimized for local hardware inference without relying on external cloud APIs.

## 🚀 System Overview

OmniDoc-AI ingests PDFs, smartly chunks the text using a Parent-Child retrieval strategy, and provides high-accuracy answers using local LLMs. It is engineered with strict memory controls to prevent hardware choking.

**Key Architecture Features:**
* **Fully Local Stack:** Powered by local embeddings (`BAAI/bge-small-en-v1.5`) and local LLMs (`Phi-3.5` via Ollama).
* **Ultra-Fast Semantic Caching:** Utilizes FAISS to cache previous answers. If a new query is >85% semantically similar to a previous one, it bypasses the LLM compute entirely, responding in milliseconds.
* **Hardware Optimized:** Features RAM-safe streaming for large PDFs (capped at ~10MB RAM usage regardless of file size). Disk writes for FAISS are grouped to lifespan events to prevent SSD wear.
* **Smart Context Squeeze:** Uses FlashRank to rerank the top retrieved chunks, then extracts a +/- 300 character "window" from the original parent page. This gives the LLM precise context without bloating the context window.

## ⚙️ The OmniDoc-AI Flow

1. **Ingestion (`/upload`):** 
   * A PDF is uploaded and saved temporarily via RAM-safe streaming.
   * LangChain extracts and splits the text into 400-character child chunks.
   * Full page text is stored in SQLite (Parent), while chunks are vectorized into ChromaDB (Child).
2. **Querying (`/query`):**
   * **Layer 1 (Fast Path):** The question is embedded and checked against the FAISS cache. Matches are returned instantly.
   * **Layer 2 (Deep Retrieval):** ChromaDB fetches the top 15 relevant chunks.
   * **Layer 3 (Reranking):** FlashRank strictly filters the chunks down to the top 3.
   * **Layer 4 (Context Assembly):** The system pulls the expanded parent text window from SQLite.
   * **Layer 5 (Generation):** Phi-3.5 generates a precise answer based solely on the assembled context, and the new result is cached.

## 🛠️ Tech Stack
* **Core Framework:** FastAPI
* **Databases:** SQLite (Parent Text), ChromaDB (Vector Store), FAISS (Semantic Cache)
* **Embeddings:** FastEmbed (`BAAI/bge-small-en-v1.5`)
* **LLM Engine:** ChatOllama (`Phi-3.5`)
* **Reranker:** FlashRank

## 🎛️ Architecture Customization

OmniDoc-AI is highly modular. You can easily swap out components in `main.py` to match your hardware capabilities.

**1. LLM Engine (via Ollama)**
* **Low-End Hardware (Default):** `phi3.5` or `qwen2.5:0.5b` (Fast inference, low RAM).
* **Mid-Range Hardware:** `llama3.2:3b` or `gemma2:2b` (Balanced speed and reasoning).
* **High-End Hardware:** `llama3.1:8b` or `mistral` (Best for complex, enterprise-level reasoning).

**2. Embeddings**
* **Default:** `BAAI/bge-small-en-v1.5` (via FastEmbed). Highly optimized for fast, multi-threaded CPU execution.
* **Alternative:** `nomic-embed-text` (via OllamaEmbeddings). Great if you want to keep your entire pipeline unified under Ollama.

**3. Reranker**
* **Default:** `FlashRank` (Tiny model). Ultra-lightweight and CPU-optimized.
* **Alternative:** You can initialize FlashRank with heavier models (e.g., `ms-marco-MiniLM-L-6-v2`) for better precision, or swap to `CrossEncoder` from `sentence-transformers` if you have a dedicated GPU.

## 💻 Installation & Setup

### Prerequisites
1. Python 3.9+ installed.
2. [Ollama](https://ollama.com/) installed and running locally.
3. Pull the required model:
   ```bash
   ollama run phi3.5


### Quick start
#### 1. Clone the repository

Bash
git clone [https://github.com/Jai0406/OmniDoc-AI.git](https://github.com/Jai0406/OmniDoc-AI.git)
cd OmniDoc-AI

#### 2. Create a virtual env.

#### Windows

DOS
python -m venv myvenv
myvenv\Scripts\activate

#### Mac/Linux

Bash
python3 -m venv myvenv
source myvenv/bin/activate


#### 3. Install dependencies

Bash
pip install -r requirements.txt


#### 4. Launch the OmniDoc Engine

Bash
uvicorn main:app --host 0.0.0.0 --port 8000 --reload


### 📂 Project Structure


main.py: The robust FastAPI backend application that handles document ingestion, semantic routing, the RAG generation logic, and serves the API endpoints (/upload, /query, /documents).

requirements.txt: Manifest of all Python libraries required to run the project.

document_store.db: (Auto-generated) SQLite database managing document metadata and full parent page texts for smart context assembly.

chroma_db/: (Auto-generated) Directory containing the Chroma vector database storing the child chunks for semantic search.

faiss_cache.index: (Auto-generated) FAISS index file for ultra-fast semantic caching of previous questions to save LLM compute time.

cache_texts.pkl: (Auto-generated) Pickle file storing the text answers linked to the FAISS cache layer.

Developed by @Jai0406