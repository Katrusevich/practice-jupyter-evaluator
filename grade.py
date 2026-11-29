"""Оцінити один ноутбук з консолі.

    python grade.py шлях\до\ноутбука.ipynb      →  reports/report_v2_<ім'я>.html
"""

import argparse
import logging

from ai_grader.pipeline import MODEL, grade_notebook, run_cli


def main() -> int:
    ap = argparse.ArgumentParser(description="AI Grader v2 (LangGraph)")
    ap.add_argument("notebook_path")
    ap.add_argument("-v", "--verbose", action="store_true", help="детальне логування")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", datefmt="%H:%M:%S")

    print(f"Модель: {MODEL}")
    res = grade_notebook(args.notebook_path)
    print(f"\nЗагалом: {res['total']} / {res['max_total']} б.\nЗвіт: {res['report_path']}")
    return 0


if __name__ == "__main__":
    run_cli(main)
