import os

from dotenv import load_dotenv

if os.getenv("DOW_DOTENV", "1") != "0":  # DOW_DOTENV=0: ignore any .env file (tests, CI)
    load_dotenv()

# All provider keys are optional: features that need them degrade to deterministic logic.
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_PUBLISHABLE_KEY = os.getenv("SUPABASE_PUBLISHABLE_KEY")
