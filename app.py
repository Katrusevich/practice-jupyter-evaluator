"""Веб-сервіс AI Grader v2 (FastAPI) для Render.

Локально:  uvicorn app:app --reload   →  http://localhost:8000
"""

import logging
import os
import secrets
import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import HTMLResponse

from ai_grader.pages import render_index
from ai_grader.pipeline import MODEL, MissingTagsError, grade_notebook

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("app")

app = FastAPI(title="AI Grader v2")
ACCESS_KEY = os.getenv("ACCESS_KEY", "")
MAX_MB = 15


def _error(message: str, status: int) -> HTMLResponse:
    """Помилку показуємо на тій самій гарній сторінці, а не сирим JSON."""
    return HTMLResponse(render_index(MODEL, error=message), status_code=status)


@app.get("/health")
def health():
    return {"status": "ok", "model": MODEL}


@app.get("/", response_class=HTMLResponse)
def index():
    return render_index(MODEL)


@app.post("/grade", response_class=HTMLResponse)
def grade(file: UploadFile = File(...), key: str = Form(...)):
    # sync-функція: FastAPI виконає її в окремому потоці і не заблокує сервер
    if not ACCESS_KEY or not secrets.compare_digest(key, ACCESS_KEY):
        return _error("Невірний ключ доступу.", 401)
    if not (file.filename or "").endswith(".ipynb"):
        return _error("Потрібен файл .ipynb.", 400)
    data = file.file.read(MAX_MB * 1024 * 1024 + 1)
    if len(data) > MAX_MB * 1024 * 1024:
        return _error(f"Файл більший за {MAX_MB} МБ.", 413)

    tmp = Path(tempfile.mkdtemp())
    try:
        nb = tmp / Path(file.filename).name
        nb.write_bytes(data)
        return grade_notebook(nb, out_dir=tmp)["html"]
    except MissingTagsError as exc:
        return _error(str(exc), 422)
    except ValueError as exc:  # битий .ipynb
        return _error(f"Не вдалося прочитати ноутбук: {exc}", 400)
    except Exception:
        logger.exception("Помилка оцінювання")
        return _error("Під час оцінювання сталася помилка. Спробуйте ще раз за хвилину.", 500)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
