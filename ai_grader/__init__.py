"""AI Grader v2: мультиагентне оцінювання Jupyter-ноутбуків на LangGraph.

Усі шляхи рахуються від кореня проєкту, тож запуск працює з будь-якої папки.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"      # grading_config.json, rubric.md, knowledge/ (лекції)
REPORTS_DIR = ROOT / "reports"    # HTML-звіти з консолі (не в git)
LOGS_DIR = ROOT / "logs"          # runs.jsonl (не в git)
EVAL_DIR = ROOT / "eval"          # оцінки викладача, ноутбуки, результати
