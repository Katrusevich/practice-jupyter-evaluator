"""Гібридний пошук по рубриці та лекціях: FAISS (за змістом) + BM25 (за словами), злиття через RRF.

Джерела: config/rubric.md і всі .md/.txt з config/knowledge/ (туди можна покласти лекції).
Індекс FAISS зберігається у faiss_index/ і перебудовується сам, якщо змінились джерела.
Якщо ембеддинги недоступні (немає мережі/ключа) — працює тільки BM25.
"""

import hashlib
import json
import logging
import os
import re
from pathlib import Path

from langchain_text_splitters import RecursiveCharacterTextSplitter
from rank_bm25 import BM25Okapi

from . import CONFIG_DIR, ROOT

logger = logging.getLogger(__name__)

INDEX_DIR = ROOT / "faiss_index"
EMBED_MODEL = os.getenv("EMBED_MODEL", "models/gemini-embedding-001")
RRF_K = 60  # стандартна константа Reciprocal Rank Fusion


def _tokenize(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


class RubricRAG:
    def __init__(self, rubric_path: Path = CONFIG_DIR / "rubric.md", knowledge_dir: Path = CONFIG_DIR / "knowledge"):
        self.chunks = self._load_chunks(rubric_path, knowledge_dir)
        self.bm25 = BM25Okapi([_tokenize(c) for c in self.chunks])
        self.vs = self._load_or_build_faiss()
        logger.info("RAG: %d фрагментів, FAISS: %s", len(self.chunks), "так" if self.vs else "ні (лише BM25)")

    @staticmethod
    def _load_chunks(rubric_path: str, knowledge_dir: str) -> list[str]:
        sources = [Path(rubric_path)]
        kdir = Path(knowledge_dir)
        if kdir.is_dir():
            sources += sorted(p for p in kdir.rglob("*") if p.suffix in (".md", ".txt"))

        splitter = RecursiveCharacterTextSplitter(
            chunk_size=700, chunk_overlap=100,
            separators=["\n### ", "\n## ", "\n* ", "\n\n", "\n", " "],
        )
        chunks = []
        for src in sources:
            if not src.exists():
                logger.warning("RAG: файл %s не знайдено", src)
                continue
            text = src.read_text(encoding="utf-8")
            chunks += [f"[{src.name}] {c.strip()}" for c in splitter.split_text(text) if c.strip()]
        if not chunks:
            chunks = ["Рубрика відсутня. Оцінюй логічно на свій розсуд."]
        return chunks

    def _fingerprint(self) -> str:
        h = hashlib.sha256(EMBED_MODEL.encode())
        for c in self.chunks:
            h.update(c.encode("utf-8"))
        return h.hexdigest()

    def _load_or_build_faiss(self):
        try:
            from langchain_community.vectorstores import FAISS
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            emb = GoogleGenerativeAIEmbeddings(model=EMBED_MODEL)
            meta = INDEX_DIR / "meta.json"
            fp = self._fingerprint()

            if meta.exists() and json.loads(meta.read_text(encoding="utf-8")).get("fingerprint") == fp:
                return FAISS.load_local(str(INDEX_DIR), emb, allow_dangerous_deserialization=True)

            logger.info("RAG: будую індекс FAISS (джерела змінились або індексу ще немає)")
            vs = FAISS.from_texts(self.chunks, emb, metadatas=[{"id": i} for i in range(len(self.chunks))])
            vs.save_local(str(INDEX_DIR))
            meta.write_text(json.dumps({"fingerprint": fp, "model": EMBED_MODEL}), encoding="utf-8")
            return vs
        except Exception as exc:  # мережа, ключ, квота — не валимо оцінювання
            logger.warning("RAG: FAISS недоступний, працюю лише з BM25 (%s)", exc)
            return None

    def search(self, query: str, k: int = 4, pool: int = 10) -> list[str]:
        """Повертає k найрелевантніших фрагментів (RRF-злиття BM25 і FAISS)."""
        scores: dict[int, float] = {}

        bm25_scores = self.bm25.get_scores(_tokenize(query))
        bm25_rank = sorted(range(len(self.chunks)), key=lambda i: bm25_scores[i], reverse=True)[:pool]
        for rank, idx in enumerate(bm25_rank):
            scores[idx] = scores.get(idx, 0.0) + 1.0 / (RRF_K + rank + 1)

        if self.vs is not None:
            try:
                docs = self.vs.similarity_search(query, k=min(pool, len(self.chunks)))
                for rank, doc in enumerate(docs):
                    idx = doc.metadata.get("id")
                    if idx is not None:
                        scores[idx] = scores.get(idx, 0.0) + 1.0 / (RRF_K + rank + 1)
            except Exception as exc:
                logger.warning("RAG: помилка пошуку FAISS, лише BM25 (%s)", exc)

        best = sorted(scores, key=scores.get, reverse=True)[:k]
        return [self.chunks[i] for i in best]


if __name__ == "__main__":
    # Швидка перевірка пошуку: python -m ai_grader.rag "графіки loss для нейромережі"
    import sys
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(level=logging.INFO)
    q = " ".join(sys.argv[1:]) or "Завдання 2: Власна нейромережа"
    for i, chunk in enumerate(RubricRAG().search(q), 1):
        print(f"--- {i} ---\n{chunk}\n")
