import os
import httpx
from dotenv import load_dotenv
from fastapi import HTTPException
from langchain_ollama import ChatOllama

load_dotenv()

# ==========================================
# BRAND & SYSTEM CONSTANTS
# ==========================================
APP_NAME    = "DocSecure"
APP_TAGLINE = "Security. Intelligence. Trust."
APP_VERSION = "1.0"

DATA_DIR         = "storage"
os.makedirs(DATA_DIR, exist_ok=True)

DB_FILE          = os.path.join(DATA_DIR, "docsecure.db")
CHROMA_DIR       = os.path.join(DATA_DIR, "chroma_db")
FAISS_DIM        = 384
FAISS_INDEX_FILE = os.path.join(DATA_DIR, "faiss_cache.index")
FAISS_TEXTS_FILE = os.path.join(DATA_DIR, "cache_texts.pkl")

SYSTEM_THREADS         = int(os.getenv("DOCSECURE_THREADS", 4))
ADMIN_SAT_TOKEN        = os.getenv("ADMIN_SAT_TOKEN", "").strip()
STORAGE_QUOTA_MB       = int(os.getenv("DOCSECURE_STORAGE_QUOTA_MB", 500))
EXACT_THRESHOLD        = 0.97
CROSS_FORMAT_THRESHOLD = 0.90
UPDATE_THRESHOLD       = 0.50
CONTAINMENT_THRESHOLD  = 0.80

# ==========================================
# API KEYS & TIERED MODEL LISTS
# ==========================================
GROQ_API_KEY       = os.getenv("GROQ_API_KEY", "").strip()
GEMINI_API_KEY     = os.getenv("GEMINI_API_KEY", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
LOCAL_OLLAMA_MODEL = os.getenv("LOCAL_OLLAMA_MODEL", "llama3.2:latest").strip()

GROQ_MODELS = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-20b",
]

GEMINI_MODELS = [
    "gemini-3.8-flash",
    "gemini-2.5-flash",
    "gemini-3.5-flash",
]

OPENROUTER_MODELS = [
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "google/gemma-4-26b-a4b-it:free",
]

# Local Last-Resort / Sovereign LLM
local_llm = ChatOllama(
    model=LOCAL_OLLAMA_MODEL,
    temperature=0.15,
    num_ctx=4096,
    num_thread=SYSTEM_THREADS,
)

# ==========================================
# SECURITY GUARDRAILS & QUERY ROUTING
# ==========================================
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

SYSTEM_PROMPT_TEXT = (
    "You are DocSecure, a zero-trust enterprise document intelligence assistant. "
    "Answer strictly using ONLY the provided context. Be thorough and complete—include ALL relevant types, "
    "categories, definitions, and details present in the context without omitting any item.\n"
    "Rules:\n"
    "1. Write in clear, natural paragraphs for explanations and definitions. Do NOT turn every sentence into a bullet point.\n"
    "2. Use a bulleted list ONLY when enumerating distinct types, items, or steps, and keep each item concise.\n"
    "3. Do NOT add greetings, conversational fillers, or textbook conclusions.\n"
    "4. Do NOT expose internal IDs, hashes, or bracket tags like [doc_id].\n"
    "5. If the context does not contain the answer, state that clearly in one sentence."
)


def route_query_to_sources(question: str) -> list[str]:
    q_lower = question.lower()
    matched = [st for st, kws in QUERY_ROUTING_KEYWORDS.items() if any(kw in q_lower for kw in kws)]
    return matched if matched else ["document", "report"]


def is_sensitive_query(question: str) -> bool:
    q_lower = question.lower()
    return any(kw in q_lower for kw in SENSITIVE_KEYWORDS)


# ==========================================
# MULTI-TIER CLOUD CASCADE + LOCAL FALLBACK
# ==========================================
async def generate_with_cascade(context: str, question: str, force_local: bool = False) -> tuple[str, str]:
    """
    Runs Turbo Cloud Cascade (Groq -> Gemini -> OpenRouter -> Local Ollama)
    unless force_local is True (restricted document or explicit local mode).
    Returns: (answer_text, actual_model_used)
    """
    user_prompt = f"CONTEXT:\n{context}\n\nQUESTION:\n{question}\n\nANSWER:"

    if not force_local:
        async with httpx.AsyncClient() as client:
            # Tier 1: Groq
            if GROQ_API_KEY:
                for model in GROQ_MODELS:
                    try:
                        r = await client.post(
                            "https://api.groq.com/openai/v1/chat/completions",
                            headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                            json={
                                "model": model,
                                "messages": [
                                    {"role": "system", "content": SYSTEM_PROMPT_TEXT},
                                    {"role": "user", "content": user_prompt},
                                ],
                                "temperature": 0.15,
                                "max_tokens": 1500,
                            },
                            timeout=14.0,
                        )
                        if r.status_code == 200:
                            ans = r.json()["choices"][0]["message"]["content"].strip()
                            print(f"[LLM Cascade] Served by groq/{model}")
                            return ans, f"groq/{model}"
                    except Exception as e:
                        print(f"[LLM Cascade] groq/{model} skipped: {e}")

            # Tier 2: Google AI Studio (Gemini)
            if GEMINI_API_KEY:
                for model in GEMINI_MODELS:
                    try:
                        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
                        r = await client.post(
                            url,
                            json={
                                "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT_TEXT}]},
                                "contents": [{"parts": [{"text": user_prompt}]}],
                                "generationConfig": {"temperature": 0.15, "maxOutputTokens": 700},
                            },
                            timeout=18.0,
                        )
                        if r.status_code == 200:
                            ans = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                            print(f"[LLM Cascade] Served by gemini/{model}")
                            return ans, f"gemini/{model}"
                    except Exception as e:
                        print(f"[LLM Cascade] gemini/{model} skipped: {e}")

            # Tier 3: OpenRouter Free Tier
            if OPENROUTER_API_KEY:
                for model in OPENROUTER_MODELS:
                    try:
                        r = await client.post(
                            "https://openrouter.ai/api/v1/chat/completions",
                            headers={
                                "Authorization": f"Bearer {OPENROUTER_API_KEY}",
                                "Content-Type": "application/json",
                                "HTTP-Referer": "http://localhost:8000",
                                "X-Title": APP_NAME,
                            },
                            json={
                                "model": model,
                                "messages": [
                                    {"role": "system", "content": SYSTEM_PROMPT_TEXT},
                                    {"role": "user", "content": user_prompt},
                                ],
                                "temperature": 0.15,
                                "max_tokens": 1500,
                            },
                            timeout=22.0,
                        )
                        if r.status_code == 200:
                            ans = r.json()["choices"][0]["message"]["content"].strip()
                            print(f"[LLM Cascade] Served by openrouter/{model}")
                            return ans, f"openrouter/{model}"
                    except Exception as e:
                        print(f"[LLM Cascade] openrouter/{model} skipped: {e}")

    # Tier 4 / Sovereign Lock: Local Ollama
    try:
        full_prompt = f"{SYSTEM_PROMPT_TEXT}\n\n{user_prompt}"
        res = await local_llm.ainvoke(full_prompt)
        label = f"local/{LOCAL_OLLAMA_MODEL} (sovereign)" if force_local else f"local/{LOCAL_OLLAMA_MODEL} (fallback)"
        print(f"[LLM Cascade] Served by {label}")
        return res.content.strip(), label
    except Exception as e:
        raise HTTPException(503, f"All cloud models and local Ollama ({LOCAL_OLLAMA_MODEL}) failed: {e}")