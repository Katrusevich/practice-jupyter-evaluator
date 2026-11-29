"""Ставить теги завдань на перші комірки, нічого більше в ноутбуці не змінюючи.

    python tag_notebook.py вхід.ipynb вихід.ipynb 0:task-1-data 15:task-2-ann 18:task-3-keras 36:task-4-conclusions

Число — номер комірки (з 0), з якої починається завдання. Парсер сам віднесе
наступні комірки до цього ж завдання, доки не зустріне тег наступного.
"""

import json
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) < 4:
        print(__doc__)
        return 1
    src, dst, marks = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    nb = json.loads(src.read_text(encoding="utf-8"))

    for mark in marks:
        index, tag = mark.split(":", 1)
        cell = nb["cells"][int(index)]
        tags = cell.setdefault("metadata", {}).setdefault("tags", [])
        if tag not in tags:
            tags.append(tag)
        first_line = "".join(cell["source"]).strip().splitlines()[0][:60]
        print(f"комірка {index} → {tag}: {first_line}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Збережено: {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
