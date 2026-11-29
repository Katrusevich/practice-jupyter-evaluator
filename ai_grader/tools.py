"""Інструменти агента-аналітика: статичний аналіз коду студента.

Код студента НЕ виконується: AST лише розбирає текст, ruff лише читає файл.
Код потрапляє в інструменти зі стану графа (InjectedState), тому LLM
не мусить пересилати весь код в аргументах виклику.
"""

import ast
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState

logger = logging.getLogger(__name__)

# Рядки Jupyter-магії (%matplotlib, !pip ...) ламають ast.parse і ruff
_MAGIC_RE = re.compile(r"^\s*[%!].*$", re.MULTILINE)

KNOWN_LIBS = ("numpy", "pandas", "sklearn", "tensorflow", "keras", "torch", "matplotlib", "seaborn", "scipy")


def clean_code(code: str) -> str:
    """Прибирає Jupyter-магію, щоб код можна було розібрати як звичайний Python."""
    return _MAGIC_RE.sub("pass  # magic", code or "")


def _parse_blocks(code: str) -> tuple[list[ast.AST], int]:
    """Розбирає код. Якщо цілком не парситься — склеює блоки, доки шматок не стане валідним
    (порожні рядки всередині функцій не ламають розбір). Невалідний залишок = 1 помилка."""
    cleaned = clean_code(code)
    try:
        return [ast.parse(cleaned)], 0
    except SyntaxError:
        pass
    trees, errors, buffer = [], 0, ""
    for block in cleaned.split("\n\n"):
        buffer = f"{buffer}\n\n{block}" if buffer else block
        try:
            trees.append(ast.parse(buffer))
            buffer = ""
        except SyntaxError:
            continue
    if buffer.strip():
        errors += 1
    return trees, errors


def ast_summary(code: str) -> dict:
    """Структура коду: функції, класи, бібліотеки, цикли, виклики fit/plot."""
    if not (code or "").strip():
        return {"empty": True}

    trees, syntax_errors = _parse_blocks(code)
    functions, classes, imports = [], [], set()
    loops = fit_calls = plot_calls = 0

    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.append(node.name)
            elif isinstance(node, ast.ClassDef):
                classes.append(node.name)
            elif isinstance(node, ast.Import):
                imports.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
            elif isinstance(node, (ast.For, ast.While)):
                loops += 1
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                name = node.func.attr
                if name in ("fit", "train", "backward"):
                    fit_calls += 1
                if name in ("plot", "hist", "boxplot", "scatter", "imshow", "heatmap", "histplot", "bar"):
                    plot_calls += 1

    lines = code.splitlines()
    comment_lines = sum(1 for line in lines if line.strip().startswith("#"))

    return {
        "lines": len(lines),
        "comment_lines": comment_lines,
        "blocks_parsed": len(trees),
        "blocks_with_syntax_errors": syntax_errors,
        "functions": functions[:30],
        "classes": classes[:30],
        "imports": sorted(imports),
        "ml_libs_used": [lib for lib in KNOWN_LIBS if lib in imports],
        "loops": loops,
        "training_calls": fit_calls,
        "plot_calls": plot_calls,
    }


def _ruff_bin() -> str | None:
    """Шукає ruff поруч з інтерпретатором (venv), потім у PATH."""
    scripts = Path(sys.executable).parent
    for name in ("ruff.exe", "ruff"):
        candidate = scripts / name
        if candidate.exists():
            return str(candidate)
    return shutil.which("ruff")


def ruff_summary(code: str, limit: int = 20) -> dict:
    """Лінтинг ruff: явні помилки (F), стиль (E/W). Довжину рядків ігноруємо."""
    if not (code or "").strip():
        return {"empty": True}
    ruff = _ruff_bin()
    if not ruff:
        return {"error": "ruff не встановлено"}

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "student.py"
        src.write_text(clean_code(code), encoding="utf-8")
        try:
            proc = subprocess.run(
                [ruff, "check", str(src), "--output-format", "json", "--no-cache",
                 # F821/F811: змінні з інших комірок ноутбука — це не помилка студента
                 "--select", "E,F,W", "--ignore", "E501,E402,F401,F821,F811,W291,W292,W293"],
                capture_output=True, text=True, timeout=30,
            )
            issues = json.loads(proc.stdout or "[]")
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as exc:
            logger.warning("ruff не відпрацював: %s", exc)
            return {"error": str(exc)}

    by_code: dict[str, int] = {}
    for item in issues:
        by_code[item["code"]] = by_code.get(item["code"], 0) + 1

    return {
        "total_issues": len(issues),
        "by_code": by_code,
        "examples": [
            {"line": i["location"]["row"], "code": i["code"], "message": i["message"]}
            for i in issues[:limit]
        ],
    }


# --- Обгортки для LLM (function calling) ---

@tool
def analyze_ast(code: Annotated[str, InjectedState("code")]) -> str:
    """Статичний розбір коду студента через AST: функції, класи, імпорти,
    бібліотеки ML, цикли, кількість викликів навчання (fit) і побудови графіків,
    кількість коментарів і блоків із синтаксичними помилками. Код не запускається."""
    return json.dumps(ast_summary(code), ensure_ascii=False)


@tool
def run_ruff(code: Annotated[str, InjectedState("code")]) -> str:
    """Перевірка коду студента лінтером ruff: невизначені змінні, помилки,
    проблеми стилю. Повертає кількість зауважень і приклади. Код не запускається."""
    return json.dumps(ruff_summary(code), ensure_ascii=False)


TOOLS = [analyze_ast, run_ruff]
