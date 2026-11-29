"""Рендер HTML-сторінок (Jinja2). CSS вбудовується в сторінку,
тому звіт — один самодостатній файл: його можна зберегти, надіслати або роздрукувати."""

from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

BASE = Path(__file__).parent
_env = Environment(loader=FileSystemLoader(BASE / "templates"), autoescape=select_autoescape(["html"]))


def _css() -> str:
    return (BASE / "static" / "css" / "style.css").read_text(encoding="utf-8")


def _level(pct: float) -> str:
    return "good" if pct >= 80 else ("warn" if pct >= 50 else "bad")


def render_index(model: str, error: str = "") -> str:
    return _env.get_template("index.html").render(css=_css(), model=model, error=error)


def render_report(filename: str, model: str, results: dict[str, dict[str, Any]],
                  total: int, max_total: int, bonus: int = 0, bonus_max: int = 0) -> str:
    tasks = []
    for r in results.values():
        d = r.get("details") or {}
        pct = round(min(r["score"] / r["max_points"] * 100, 100), 1) if r["max_points"] else 0
        tasks.append({
            "name": r["name"], "score": r["score"], "max_points": r["max_points"],
            "pct": pct, "level": _level(pct), "error": r.get("error", ""),
            "code_score": d.get("code_score", 0), "text_score": d.get("text_score", 0),
            "graphs_score": d.get("graphs_score", 0), "bonus_score": r.get("bonus", 0),
            "feedback": d.get("feedback", ""), "attempts": r.get("attempts", 0),
            "approved": r.get("approved", False), "images": r.get("images", []),
        })
    return _env.get_template("report.html").render(
        css=_css(), filename=filename, model=model, tasks=tasks, total=total, max_total=max_total,
        bonus=bonus, bonus_max=bonus_max,
        pct=round(total / max_total * 100) if max_total else 0,
        generated_at=datetime.now().strftime("%d.%m.%Y %H:%M"),
    )
