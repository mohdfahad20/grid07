import os

BASE_DIR = "."  # current folder (Grid07)

structure = {
    "": ["config.py", "main.py", ".env.example"],
    "utils": ["embeddings.py"],
    "phase1": ["router.py"],
    "phase2": ["content_engine.py"],
    "phase3": ["combat_engine.py"],
    "logs": ["execution_log.md"]
}

file_templates = {
    "config.py": """# Bot personas + environment config

import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    MODEL_NAME = os.getenv("MODEL_NAME", "gpt-4")
""",

    "main.py": """# Entry point to run all phases + auto log

from datetime import datetime

LOG_FILE = "logs/execution_log.md"

def log(message):
    with open(LOG_FILE, "a") as f:
        f.write(f"{datetime.now()} - {message}\\n")

def run_all():
    log("Starting execution")

    print("Running Phase 1...")
    log("Phase 1 started")

    print("Running Phase 2...")
    log("Phase 2 started")

    print("Running Phase 3...")
    log("Phase 3 started")

    log("Execution complete")

if __name__ == "__main__":
    run_all()
""",

    ".env.example": """OPENAI_API_KEY=your_api_key_here
MODEL_NAME=gpt-4
""",

    "utils/embeddings.py": """# HuggingFace embeddings wrapper

from sentence_transformers import SentenceTransformer

model = SentenceTransformer('all-MiniLM-L6-v2')

def get_embedding(text):
    return model.encode(text)
""",

    "phase1/router.py": """# ChromaDB routing logic

def route_query(query):
    print(f"Routing: {query}")
    # TODO: implement similarity search
""",

    "phase2/content_engine.py": """# LangGraph content pipeline

def generate_content(data):
    print("Generating content...")
    # TODO: implement pipeline
""",

    "phase3/combat_engine.py": """# RAG + prompt injection defense

def combat(query):
    print("Running combat engine...")
    # TODO: implement RAG + safety
""",

    "logs/execution_log.md": "# Execution Logs\\n\\n"
}

def create_files():
    for folder, files in structure.items():
        folder_path = os.path.join(BASE_DIR, folder)

        os.makedirs(folder_path, exist_ok=True)

        for file in files:
            file_path = os.path.join(folder_path, file)

            # skip if file already exists
            if os.path.exists(file_path):
                print(f"Skipping (exists): {file_path}")
                continue

            key = os.path.join(folder, file) if folder else file
            content = file_templates.get(key, "")

            with open(file_path, "w") as f:
                f.write(content)

            print(f"Created: {file_path}")

    print("\\n✅ All missing files created successfully!")

if __name__ == "__main__":
    create_files()