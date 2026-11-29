"""Оцінка якості: порівняння підсумку AI з оцінкою викладача.

Обидві оцінки зводимо до 100-бальної шкали, де 100 — максимум за базову частину,
а бонус іде зверху (може бути більше 100). Викладач 7/6 → 7 / 6 × 100 = 117.
AI вже рахує в цій шкалі (main_v2.py: 80 б. рубрики = 100, бонус понад).

Оцінки викладача — eval/teacher_grades.json. Результат — eval/results_<модель>.md
і рядок у eval/summary.csv (прогони різних моделей не затирають один одного).

    PowerShell:  $env:GRADER_MODEL="gemini-3.1-flash-lite"; python evaluate.py
"""

import csv
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

from ai_grader import EVAL_DIR, ROOT
from ai_grader.pipeline import MODEL, grade_notebook, run_cli

GRADES_FILE = EVAL_DIR / "teacher_grades.json"
TOLERANCE = 10  # розбіжність до ±10 балів зі 100 вважаємо збігом


def main() -> int:
    logging.basicConfig(level=logging.WARNING)
    items = json.loads(GRADES_FILE.read_text(encoding="utf-8"))

    rows = []
    for item in items:
        print(f"Оцінюю {item['notebook']} моделлю {MODEL} ...")
        started = time.time()
        res = grade_notebook(ROOT / item["notebook"], out_dir=EVAL_DIR)
        failed = [r["name"] for r in res["results"].values() if r.get("error")]
        teacher_100 = item["teacher_score"] / item["teacher_max"] * 100
        rows.append({
            "notebook": Path(item["notebook"]).name,
            "teacher_raw": f"{item['teacher_score']}/{item['teacher_max']}", "teacher": teacher_100,
            "ai": res["total"], "diff": res["total"] - teacher_100, "seconds": time.time() - started,
            "rounds": sum(r["attempts"] for r in res["results"].values()), "failed": failed,
        })

    mae = sum(abs(r["diff"]) for r in rows) / len(rows)
    close = 100 * sum(abs(r["diff"]) <= TOLERANCE for r in rows) / len(rows)
    avg_time = sum(r["seconds"] for r in rows) / len(rows)

    lines = [
        f"# Оцінка якості — {MODEL}",
        f"_{datetime.now():%Y-%m-%d %H:%M} · робіт: {len(rows)}_",
        "",
        "| Метрика | Значення |", "|---|---|",
        f"| MAE (бали зі 100) | {mae:.1f} |",
        f"| Збіг у межах ±{TOLERANCE} б. | {close:.0f}% |",
        f"| Час на одну роботу | {avg_time:.0f} с |",
        "",
        "_Шкала: 100 — максимум за базову частину, бонус понад 100._",
        "",
        "| Робота | Викладач | Викладач /100 | AI /100 | Різниця | Раундів рецензії |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        note = f" ⚠ не оцінено: {', '.join(r['failed'])}" if r["failed"] else ""
        lines.append(f"| {r['notebook']} | {r['teacher_raw']} | {r['teacher']:.0f} | {r['ai']} | "
                     f"{r['diff']:+.0f} | {r['rounds']} |{note}")

    safe_model = re.sub(r"[^\w.-]", "_", MODEL)
    out = EVAL_DIR / f"results_{safe_model}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")

    summary = EVAL_DIR / "summary.csv"
    new = not summary.exists()
    with summary.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "model", "mae", "within_tol_pct", "sec_per_notebook", "n"])
        w.writerow([f"{datetime.now():%Y-%m-%d %H:%M}", MODEL, f"{mae:.2f}", f"{close:.0f}",
                    f"{avg_time:.0f}", len(rows)])

    print("\n".join(lines))
    print(f"\nЗбережено: {out}")
    return 0


if __name__ == "__main__":
    run_cli(main)
