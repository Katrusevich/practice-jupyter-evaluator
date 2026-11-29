"""Показує моделі Gemini, доступні вашому ключу (GOOGLE_API_KEY з .env).

    python test.py

Назву з цього списку можна вписати в .env: GRADER_MODEL=... або GRADER_FALLBACK_MODEL=...
"""

from dotenv import load_dotenv
from google import genai

load_dotenv()
client = genai.Client()  # ключ береться з GOOGLE_API_KEY

for m in client.models.list():
    if "generateContent" in (m.supported_actions or []):
        print(m.name.removeprefix("models/"))
