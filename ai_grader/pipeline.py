"""Оцінювання цілого ноутбука: розбір за тегами → граф (graph.py) на кожне завдання → HTML-звіт.

Запуск з консолі — через grade.py у корені проєкту.
"""

import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

load_dotenv()

from . import CONFIG_DIR, LOGS_DIR, REPORTS_DIR  # noqa: E402
from .graph import MODEL, build_graph, grade_task  # noqa: E402
from .pages import render_report  # noqa: E402
from .parser import extract_task_data, load_notebook  # noqa: E402

logger = logging.getLogger("main_v2")

LOG_FILE = LOGS_DIR / "runs.jsonl"
# Скільки завдань оцінювати одночасно. 2 — у 2 рази швидше і ще в межах безкоштовного ліміту;
# якщо часто бачите 429, поставте GRADER_WORKERS=1.
WORKERS = max(1, int(os.getenv("GRADER_WORKERS", "2")))
_log_lock = threading.Lock()


class MissingTagsError(Exception):
    """У ноутбуці немає жодного тегу завдань. Теги — частина вимог до оформлення."""


def load_config() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "grading_config.json").read_text(encoding="utf-8"))


def log_run(record: dict[str, Any]) -> None:
    """Дописує один запис у logs/runs.jsonl (один рядок — одне завдання)."""
    LOG_FILE.parent.mkdir(exist_ok=True)
    with _log_lock, LOG_FILE.open("a", encoding="utf-8") as f:  # пишуть кілька потоків
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def grade_notebook(notebook_path: str | Path, out_dir: str | Path | None = None) -> dict[str, Any]:
    """Оцінює ноутбук. Повертає {'html', 'report_path', 'total', 'max_total', 'results'}."""
    notebook_path = Path(notebook_path)
    config = load_config()
    parts = config["parts"]
    extracted = extract_task_data(load_notebook(notebook_path), parts)
    if not any(d["code"] or d["text"] or d["images"] for d in extracted.values()):
        tags = ", ".join(p["tag"] for p in parts)
        raise MissingTagsError(
            f"У ноутбуці немає тегів завдань. Поставте тег на першу комірку кожного завдання: {tags}.")
    if not os.getenv("GOOGLE_API_KEY"):
        raise RuntimeError("GOOGLE_API_KEY не задано (файл .env локально або Environment на Render)")

    build_graph()  # будуємо граф і RAG-індекс один раз, до запуску потоків
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    futures = [pool.submit(_grade_part, p, extracted, notebook_path.name) for p in parts]
    # Чекаємо короткими кроками: так Ctrl+C у Windows спрацьовує одразу, а не після всіх завдань
    while not all(f.done() for f in futures):
        wait(futures, timeout=0.5)
    pool.shutdown()
    entries = [f.result() for f in futures]
    results = {p["id"]: e for p, e in zip(parts, entries)}

    # 100-бальна шкала: уся базова частина (80 б. рубрики) = 100, бонус іде зверху,
    # тож за додаткову роботу підсумок може бути більшим за 100 (як 7/6 у викладача).
    base_max = sum(p["max_points"] for p in parts)
    to_100 = 100 / base_max
    bonus_raw = min(sum(e["bonus"] for e in entries), config.get("bonus_max", 0))
    bonus = round(bonus_raw * to_100)
    bonus_max = round(config.get("bonus_max", 0) * to_100)
    total = round(sum(e["score"] for e in entries) * to_100) + bonus
    max_total = 100

    html = render_report(notebook_path.name, MODEL, results, total, max_total, bonus, bonus_max)
    report_dir = Path(out_dir or REPORTS_DIR)
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"report_v2_{notebook_path.stem}.html"
    report_path.write_text(html, encoding="utf-8")
    return {"html": html, "report_path": report_path, "total": total, "max_total": max_total, "results": results}


def _grade_part(part: dict[str, Any], extracted: dict[str, Any], notebook_name: str) -> dict[str, Any]:
    """Оцінює одне завдання. Помилку не прокидає: повертає картку з поясненням."""
    data = extracted.get(part["tag"], {"text": "", "code": "", "images": []})
    entry = {"name": part["name"], "max_points": part["max_points"], "score": 0, "bonus": 0,
             "details": {}, "images": data["images"], "attempts": 0, "approved": False, "error": ""}

    started = time.time()
    try:
        st = grade_task(part["name"], part["max_points"], data, part.get("rubric_query", ""))
    except Exception as exc:
        logger.exception("Не вдалося оцінити %s", part["name"])
        log_run({"ts": time.time(), "model": MODEL, "notebook": notebook_name,
                 "task": part["id"], "error": str(exc)[:300]})
        entry["error"] = "Сервіс Gemini зараз перевантажений, це завдання не оцінено. Спробуйте ще раз пізніше."
        return entry

    g = st["grade"]
    # Базові бали не можуть перевищити максимум завдання; бонус рахуємо окремо
    score = min(g["code_score"] + g["text_score"] + g["graphs_score"], part["max_points"])
    seconds = round(time.time() - started, 1)
    print(f"{part['name']}: {score}/{part['max_points']} б. (+{g['bonus_score']} бонус) | "
          f"раундів рецензії: {st['attempts']} | {seconds} с")
    log_run({"ts": time.time(), "model": MODEL, "notebook": notebook_name, "task": part["id"],
             "score": score, "bonus": g["bonus_score"], "max_points": part["max_points"],
             "attempts": st["attempts"], "approved": st.get("approved"), "seconds": seconds})

    entry.update(score=score, bonus=g["bonus_score"], details=g, attempts=st["attempts"],
                 approved=bool(st.get("approved")), seconds=seconds)
    return entry


def run_cli(fn) -> None:
    """Запуск з консолі. На Ctrl+C завершуємо процес одразу: інакше Python чекав би,
    доки фонові потоки допишуть свої запити до Gemini."""
    try:
        code = fn()
    except KeyboardInterrupt:
        print("\nЗупинено (Ctrl+C).", flush=True)
        os._exit(130)
    sys.exit(code)
