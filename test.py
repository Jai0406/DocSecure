import os
import httpx
from dotenv import load_dotenv

load_dotenv()

GROQ_KEY = os.getenv("GROQ_API_KEY", "").strip()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "").strip()
OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()


def fetch_groq_models():
    print("\n=== 1. GROQ AVAILABLE MODELS ===")
    if not GROQ_KEY:
        print("GROQ_API_KEY missing in .env")
        return
    try:
        r = httpx.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {GROQ_KEY}"},
            timeout=15.0,
        )
        if r.status_code != 200:
            print(f"Error {r.status_code}: {r.text}")
            return
        models = sorted(
            m["id"] for m in r.json().get("data", [])
            if "whisper" not in m["id"].lower() and "tts" not in m["id"].lower()
        )
        for m in models:
            print(f"  - {m}")
        print(f"Total Chat/LLM Models: {len(models)}")
    except Exception as e:
        print(f"Request failed: {e}")


def fetch_gemini_models():
    print("\n=== 2. GOOGLE AI STUDIO (GEMINI) AVAILABLE MODELS ===")
    if not GEMINI_KEY:
        print("GEMINI_API_KEY missing in .env")
        return
    try:
        r = httpx.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_KEY}",
            timeout=15.0,
        )
        if r.status_code != 200:
            print(f"Error {r.status_code}: {r.text}")
            return
        models = []
        for m in r.json().get("models", []):
            if "generateContent" in m.get("supportedGenerationMethods", []):
                models.append(m["name"].replace("models/", ""))
        for m in sorted(models):
            print(f"  - {m}")
        print(f"Total Text Generation Models: {len(models)}")
    except Exception as e:
        print(f"Request failed: {e}")


def fetch_openrouter_models():
    print("\n=== 3. OPENROUTER AVAILABLE MODELS ===")
    if not OPENROUTER_KEY:
        print("OPENROUTER_API_KEY missing in .env")
        return
    try:
        r = httpx.get(
            "https://openrouter.ai/api/v1/models",
            headers={"Authorization": f"Bearer {OPENROUTER_KEY}"},
            timeout=20.0,
        )
        if r.status_code != 200:
            print(f"Error {r.status_code}: {r.text}")
            return
        all_models = r.json().get("data", [])
        free_models = []
        for m in all_models:
            pricing = m.get("pricing", {})
            if str(pricing.get("prompt", "1")) == "0" and str(pricing.get("completion", "1")) == "0":
                free_models.append(m["id"])

        print(f"Total Models on Account: {len(all_models)} | Free-Tier Models: {len(free_models)}")
        print("Free-Tier Models List:")
        for m in sorted(free_models):
            print(f"  - {m}")
    except Exception as e:
        print(f"Request failed: {e}")


if __name__ == "__main__":
    fetch_groq_models()
    fetch_gemini_models()
    fetch_openrouter_models()