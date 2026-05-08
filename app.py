import streamlit as st
import requests
import time
import uuid

API_URL = "http://localhost:8000"

st.set_page_config(
    page_title="OmniDoc-AI", page_icon="logo.png",layout="wide", initial_sidebar_state="expanded")

if "uploader_key" not in st.session_state:
    st.session_state.uploader_key = str(uuid.uuid4())

st.markdown("""
    <style>
    /* 1. HIDE THE STREAMLIT TOP HEADER (WHITE PATCH FIX) */
    header[data-testid="stHeader"] {
        background-color: transparent !important;
        background-image: none !important;
        border: none !important;
        box-shadow: none !important;
        z-index: 0 !important;
    }
    
    /* Pull the content up slightly so it doesn't look empty at the top */
    .block-container {
        padding-top: 2rem !important;
    }

    /* 2. Force Seamless Off-White Background everywhere */
    .stApp, [data-testid="stAppViewContainer"], [data-testid="stSidebar"] {
        background-color: #F8FAFC !important;
    }
    
    /* 3. Add Premium Dark Border for Sidebar Separation */
    [data-testid="stSidebar"] {
        border-right: 1px solid #1E293B !important; /* Dark slate/black line */
    }
    
    /* 4. Force Text Colors to Dark Premium Gray */
    h1, h2, h3, h4, p, span, label, div {
        color: #1E293B !important;
    }
    
    /* 5. Sleek Buttons */
    .stButton>button {
        background-color: #FFFFFF !important;
        border: 1px solid #CBD5E1 !important;
        color: #0F172A !important;
        border-radius: 8px !important;
        transition: all 0.2s;
        font-weight: 500;
    }
    .stButton>button:hover {
        border-color: #3B82F6 !important;
        color: #3B82F6 !important;
        box-shadow: 0 4px 6px rgba(0,0,0,0.05) !important;
    }
    
    /* 6. File Uploader styling */
    [data-testid="stFileUploadDropzone"] {
        background-color: #FFFFFF !important;
        border: 2px dashed #CBD5E1 !important;
        border-radius: 12px !important;
        padding: 1rem !important;
    }
    
    /* 7. Registry list items background */
    .registry-box {
        background-color: #FFFFFF;
        border: 1px solid #E2E8F0;
        border-radius: 8px;
        padding: 12px;
        margin-bottom: 8px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.02);
    }
    
    hr {
        margin: 1rem 0 !important;
        border-color: #E2E8F0 !important;
    }

    /* 8. Telemetry Dashboard Styling */
    .telemetry-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        margin-bottom: 8px;
    }
    .telemetry-label {
        font-size: 13px;
        font-weight: 600;
        color: #1E293B;
    }
    .telemetry-dot-ok { color: #10B981; margin-right: 6px; font-size: 12px; }
    .telemetry-dot-err { color: #3B82F6; margin-right: 6px; font-size: 12px; }
    .telemetry-badge {
        font-size: 12px;
        color: #475569;
        background-color: #E2E8F0;
        padding: 2px 8px;
        border-radius: 12px;
        text-transform: uppercase;
        letter-spacing: 0.5px;
    }
    </style>
""", unsafe_allow_html=True)

# SIDEBAR NAVIGATION & TELEMETRY

st.sidebar.title("⌘ OmniDoc-AI")
st.sidebar.caption("Intelligent Document Retrieval Engine")
st.sidebar.markdown("<br>", unsafe_allow_html=True)

nav_choice = st.sidebar.radio("", ["✦ Query Engine", "⎈ Control Panel", "⌬ Architecture"])

st.sidebar.markdown("<br><br>", unsafe_allow_html=True)
st.sidebar.markdown("### System Telemetry")

try:
    health_res = requests.get(f"{API_URL}/health", timeout=10)
    if health_res.status_code == 200:
        engines_data = health_res.json().get("engines", {})
        for component, status in engines_data.items():
            is_ok = "ok" in str(status).lower()
            dot_class = "telemetry-dot-ok" if is_ok else "telemetry-dot-err"
            st.sidebar.markdown(f"""
                <div class="telemetry-row">
                    <div>
                        <span class="{dot_class}">●</span>
                        <span class="telemetry-label">{component}</span>
                    </div>
                    <span class="telemetry-badge">{status}</span>
                </div>
            """, unsafe_allow_html=True)
    else:
        st.sidebar.error("Telemetry offline.")
except Exception:
    st.sidebar.error("Backend offline.")

# QUERY ENGINE

if nav_choice == "✦ Query Engine":
    st.title("✦ Query Engine")
    
    doc_options = {"Global Search (All Documents)": ""}
    try:
        docs_res = requests.get(f"{API_URL}/documents", timeout=10)
        if docs_res.status_code == 200:
            for d in docs_res.json().get("documents", []):
                doc_options[d["filename"]] = d["document_id"]
    except Exception:
        pass
    st.info("💡 **Performance Tip:** Designating a specific target document streamlines the vector search pipeline, significantly reducing query latency and enhancing resolution accuracy.")
    selected_filename = st.selectbox("Select source file (Optional)", list(doc_options.keys()))
    query_text = st.text_area("Enter your query", height=120)

    if st.button("Execute Query"):
        if not query_text.strip():
            st.warning("Query cannot be empty.")
        else:
            payload = {"question": query_text, "doc_id": doc_options[selected_filename]}
            with st.spinner("Extracting context & reranking..."):
                try:
                    # Yahan pe timeout=(10, 300) lagaya hai
                    res = requests.post(f"{API_URL}/query", json=payload, timeout=(10, 300))
                    if res.status_code == 200:
                        data = res.json()
                        st.markdown("### Response")
                        st.info(data.get("answer", ""))
                        
                        sources = data.get("sources", [])
                        if sources:
                            st.markdown("**Sourced From:**")
                            for s in sources:
                                st.caption(f"↳ **{s['filename']}** (Pages: {s['page']})")
                    else:
                        st.error(f"Engine Error: {res.text}")
                except requests.exceptions.ReadTimeout:
                    st.error("Query took too long to execute. The model might be overloaded.")
                except Exception as e:
                    st.error(f"Connection lost: {e}")


# CONTROL PANEL

elif nav_choice == "⎈ Control Panel":
    st.title("⎈ Control Panel")
    
    st.subheader("Data Ingestion") #DATA INGESTION
    st.caption("Upload and vectorize PDF or DOCX payloads (Max 200MB).")
    st.info("⚠️ **Integrity Protocol:** To maintain high-fidelity retrieval and prevent redundant vector indexing, please avoid ingesting identical content across different file formats (e.g., uploading both PDF and DOCX versions of the same file).")
    uploaded_file = st.file_uploader(
        "Upload Payload", 
        type=["pdf", "docx"], 
        label_visibility="collapsed",
        key=st.session_state.uploader_key
    )
    
    if st.button("Process & Index Payload"):
        if uploaded_file is not None:
            status_container = st.empty()
            status_container.info("Uploading file to engine...")
            
            try:
                files = {"file": (uploaded_file.name, uploaded_file.getvalue(), uploaded_file.type)}
                res = requests.post(f"{API_URL}/upload", files=files, timeout=(10, 120))
                
                if res.status_code == 200:
                    job_id = res.json().get("job_id")
                    
                    while True:
                        status_res = requests.get(f"{API_URL}/upload/status/{job_id}", timeout=10)
                        if status_res.status_code == 200:
                            status_data = status_res.json()
                            state = status_data.get("status")
                            msg = status_data.get("message", "")
                            
                            if state == "done":
                                status_container.success(f"{msg}")
                                time.sleep(2)
                                st.session_state.uploader_key = str(uuid.uuid4())
                                st.rerun()
                                break
                                
                            elif state == "failed":
                                status_container.error(f"Ingestion rejected: {msg}")
                                break
                                
                            else:
                                status_container.info(f"{msg}")
                        else:
                            status_container.error("Connection lost while checking status.")
                            break
                        time.sleep(2)    
                else:
                    try:
                        err_msg = res.json().get("detail", res.text)
                    except Exception:
                        err_msg = res.text
                    status_container.error(f"Upload failed: {err_msg}")
                    
            except requests.exceptions.ReadTimeout:
                 status_container.error("Upload took too long. Check your network.")
            except Exception as e:
                status_container.error(f"Connection failed: {e}")
        else:
            st.warning("Provide a payload first.")

    st.markdown("<hr>", unsafe_allow_html=True)

    st.subheader("Memory Management") #MEMORY MANAGEMENT
    st.caption("Purge the FAISS Semantic Cache to force fresh LLM inferences for repeated queries.")
    if st.button("Purge Semantic Cache"):
        try:
            res = requests.delete(f"{API_URL}/cache", timeout=10)
            if res.status_code == 200:
                st.success("Cache purged.")
                time.sleep(1)
                st.rerun()
            else:
                st.error(f"Purge failed: {res.text}")
        except Exception as e:
            st.error(f"Backend offline: {e}")

    st.markdown("<hr>", unsafe_allow_html=True)

    #  VECTOR DB REGISTRY 
    st.subheader("Vector DB Registry")
    st.caption("Manage isolated vector chunks across your local database.")
    
    try:
        docs_res = requests.get(f"{API_URL}/documents", timeout=10)
        if docs_res.status_code == 200:
            docs = docs_res.json().get("documents", [])
            if not docs:
                st.info("Registry is empty.")
            else:
                for d in docs:
                    st.markdown("<div class='registry-box'>", unsafe_allow_html=True)
                    c1, c2, c3 = st.columns([6, 2, 1])
                    c1.markdown(f"**{d['filename']}**")
                    c2.caption(f"{d['total_pages']} pgs | {d['format'].upper()}")
                    if c3.button("Drop", key=f"del_{d['document_id']}", use_container_width=True):
                        del_res = requests.delete(f"{API_URL}/documents/{d['document_id']}", timeout=10)
                        if del_res.status_code == 200:
                            st.success("Dropped.")
                            time.sleep(1)
                            st.rerun()
                        else:
                            try:
                                err_msg = del_res.json().get("detail", del_res.text)
                            except Exception:
                                err_msg = del_res.text
                            st.error(f"Drop failed: {err_msg}")
                    st.markdown("</div>", unsafe_allow_html=True)
    except Exception as e:
        st.error(f"Could not load registry: {e}")


# VIEW 3: ARCHITECTURE

elif nav_choice == "⌬ Architecture":
    st.title("⌬ System Architecture")
    st.markdown("### OmniDoc-AI Core Pipeline")
    st.caption("A highly optimized, fully local Retrieval-Augmented Generation (RAG) engine designed for low-latency caching, strict contextual grounding, and absolute data privacy.")
    
    st.markdown("---")

    st.markdown("#### 1. Smart Ingestion & State Management")
    st.markdown("""
    * **Asynchronous Processing:** Payloads are processed in a background queue, allowing the UI to remain fully responsive during heavy document chunking and vectorization.
    * **Semantic De-duplication:** Employs SHA-256 hashing and Jaccard Similarity (Word Set analysis) to detect exact duplicates and automatically version-control slightly modified documents, preventing vector bloat.
    * **Parent-Child Mapping:** Text is dynamically split using `RecursiveCharacterTextSplitter`. Smaller chunks are vectorized for hyper-accurate search hits, while full 'parent' pages are stored in SQLite to ensure the LLM receives complete sentences.
    """)

    st.markdown("#### 2. Isolated & Targeted Vector Storage")
    st.markdown("""
    * **Engine:** `ChromaDB`
    * **Format Isolation:** PDF and DOCX embeddings are housed in completely separate vector collections (`pdf_docs` & `docx_docs`) to prevent cross-format data collision.
    * **Metadata Filtering:** Supports targeted retrieval by passing `doc_id` metadata, allowing the engine to instantly narrow the search scope to a specific document for maximum accuracy.
    """)

    st.markdown("#### 3. High-Dimensional Embedding")
    st.markdown("""
    * **Model:** `BAAI/bge-small-en-v1.5` (via FastEmbed)
    * Generates 384-dimensional semantic vectors entirely locally. Bypasses third-party cloud API latency and keeps all proprietary document data strictly on-device.
    """)

    st.markdown("#### 4. The Memory Matrix (Semantic Cache)")
    st.markdown("""
    * **Layer:** `FAISS L2 Index`
    * Acts as the absolute first line of defense. Incoming queries are vectorized and checked against a localized FAISS index. If a semantically identical question was asked recently (L2 Distance < 0.15), the system bypasses the LLM entirely and returns the cached answer in milliseconds.
    """)

    st.markdown("#### 5. Precision Reranking")
    st.markdown("""
    * **Engine:** `FlashRank`
    * Standard vector searches often return loosely related context. FlashRank intercepts the raw chunks from ChromaDB and cross-evaluates them against the specific query, strictly ordering them by logical relevance before they enter the prompt window.
    """)

    st.markdown("#### 6. Local Generative Synthesis & Citation")
    st.markdown("""
    * **Model:** `phi3.5:latest` (via Ollama)
    * The final, reranked context is injected into a strict, instruction-tuned prompt. The local LLM synthesizes the answer securely and guarantees traceability by returning exact document names and **page numbers** for every piece of sourced information.
    """)