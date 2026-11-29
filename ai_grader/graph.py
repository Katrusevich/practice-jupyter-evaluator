"""Мультиагентний граф оцінювання одного завдання на LangGraph.

    retrieve → analyze ⇄ tools → grade → review ─┐
                                   ▲              │ не схвалено (макс. MAX_REVISIONS разів)
                                   └──────────────┘
                                                  └→ END (схвалено або ліміт)

- retrieve: гібридний RAG знаходить потрібні розділи рубрики.
- analyze:  агент-аналітик (ReAct) сам викликає інструменти AST і ruff.
- grade:    агент-оцінювач ставить бали за рубрикою (бачить і графіки).
- review:   агент-рецензент перевіряє оцінку і може повернути її на доробку.
"""

import json
import logging
import os
from functools import lru_cache
from typing import Annotated, Any, TypedDict

from dotenv import load_dotenv
from langchain_core.messages import AnyMessage, HumanMessage, SystemMessage
from langchain_core.rate_limiters import InMemoryRateLimiter
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.types import RetryPolicy
from .rag import RubricRAG
from .schemas import ReviewResult, TaskEvaluation
from .tools import TOOLS

load_dotenv()
logger = logging.getLogger(__name__)

MODEL = os.getenv("GRADER_MODEL", "gemini-3.1-flash-lite")
# Резервна модель на випадок 503 «high demand». За замовчуванням вимкнена:
# назву беріть зі списку `python scripts/list_models.py` (моделі, доступні саме вашому ключу).
FALLBACK_MODEL = os.getenv("GRADER_FALLBACK_MODEL", "")


def _is_overload(exc: Exception) -> bool:
    """503 (перевантаження) і 429 (ліміт) — тимчасові, їх варто повторити пізніше."""
    text = str(exc)
    temporary = any(s in text for s in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED"))
    if temporary:
        logger.warning("Gemini тимчасово недоступний (%s), повторюю пізніше", "429 ліміт" if "429" in text else "503")
    return temporary


# LangGraph друкує повний traceback на кожен повтор — замість нього вище один короткий рядок
logging.getLogger("langgraph.pregel._retry").setLevel(logging.WARNING)


# Запитів на хвилину до однієї моделі. 12 — із запасом під безкоштовний ліміт 15.
RPM = float(os.getenv("GRADER_RPM", "12"))

# Повтор вузла графа: через 20 с, потім через 40 с — Google при 429 просить чекати до ~60 с.
OVERLOAD_RETRY = RetryPolicy(max_attempts=3, initial_interval=20, backoff_factor=2, retry_on=_is_overload)
MAX_REVISIONS = 2      # скільки разів рецензент може повернути оцінку
MAX_TOOL_ROUNDS = 3    # захист від нескінченних викликів інструментів
MAX_CODE_CHARS = 20000


class GradeState(TypedDict, total=False):
    # вхід
    task_name: str
    rubric_query: str  # заголовок розділу рубрики для пошуку (з grading_config.json)
    max_points: int
    code: str
    text: str
    images: list[dict[str, Any]]
    # проміжні дані
    rubric_context: str
    messages: Annotated[list[AnyMessage], add_messages]
    analysis: str
    # результат
    grade: dict[str, Any]
    review_notes: str
    approved: bool
    attempts: int
    history: list[dict[str, Any]]


@lru_cache(maxsize=None)
def _limiter(model: str) -> InMemoryRateLimiter:
    """Один обмежувач на модель, спільний для всіх агентів і потоків:
    запити йдуть рівномірно і не перевищують RPM (на безкоштовному тарифі 15/хв)."""
    return InMemoryRateLimiter(requests_per_second=RPM / 60, check_every_n_seconds=0.2, max_bucket_size=2)


def _chat(model: str) -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(model=model, temperature=0.1, max_retries=2, rate_limiter=_limiter(model))


def _with_fallback(make):
    """make(llm) → runnable. Якщо основна модель перевантажена (503) або в ліміті (429)
    після повторів, той самий запит іде на резервну модель."""
    primary = make(_chat(MODEL))
    if not FALLBACK_MODEL or FALLBACK_MODEL == MODEL:
        return primary
    return primary.with_fallbacks([make(_chat(FALLBACK_MODEL))])


@lru_cache(maxsize=1)
def build_graph():
    llm = _with_fallback(lambda m: m)
    analyst = _with_fallback(lambda m: m.bind_tools(TOOLS))
    grader = _with_fallback(lambda m: m.with_structured_output(TaskEvaluation))
    reviewer = _with_fallback(lambda m: m.with_structured_output(ReviewResult))
    rag = RubricRAG()

    # --- вузли ---

    def retrieve(state: GradeState) -> dict:
        # Два точкові запити: розділ саме цього завдання + розділ бонусів.
        # Інші розділи не даємо — інакше агенти вимагають чуже (напр. графіки у висновках).
        own = rag.search(state.get("rubric_query") or state["task_name"], k=1)[0]
        bonus = rag.search("Умови для автомату бонусні бали додатковий датасет", k=1)[0]
        context = f"РОЗДІЛ ЦЬОГО ЗАВДАННЯ:\n{own}"
        if bonus != own:
            context += f"\n\nБОНУСИ (лише якщо умова виконана саме в цьому блоці):\n{bonus}"
        code = (state.get("code") or "")[:MAX_CODE_CHARS] or "[код відсутній]"
        text = state.get("text") or "[текст відсутній]"
        return {
            "rubric_context": context,
            "messages": [
                SystemMessage(content=(
                    "Ти — агент-аналітик коду лабораторної з машинного навчання. "
                    "Спочатку виклич ОБИДВА інструменти: analyze_ast і run_ruff (код вони беруть самі). "
                    "Потім напиши стислий технічний аналіз українською: що з розділу рубрики реалізовано, "
                    "чого бракує, серйозні помилки. Оцінюй лише вимоги цього розділу. Бали НЕ став.\n\n"
                    + context
                )),
                HumanMessage(content=(
                    f"Завдання: {state['task_name']} (макс. {state['max_points']} б.)\n\n"
                    f"КОД СТУДЕНТА:\n```python\n{code}\n```\n\nТЕКСТ СТУДЕНТА:\n{text}"
                )),
            ],
            "attempts": 0,
            "history": [],
        }

    def analyze(state: GradeState) -> dict:
        rounds = sum(1 for m in state["messages"] if getattr(m, "tool_calls", None))
        model = analyst if rounds < MAX_TOOL_ROUNDS else llm
        reply = model.invoke(state["messages"])
        update: dict = {"messages": [reply]}
        if not getattr(reply, "tool_calls", None):
            update["analysis"] = reply.text
        return update

    def grade(state: GradeState) -> dict:
        system = (
            "Ти — агент-оцінювач лабораторних робіт. Став бали суворо за розділом рубрики цього завдання.\n"
            "Якщо розділ не має пункту «Графіки» (або «Текст», «Код») — став за нього 0 і НЕ вимагай цього "
            "у фідбеку. Пункт «Структура коду» рахуй як code_score, «Висновки» — як text_score.\n"
            f"Сума code_score + text_score + graphs_score не може перевищувати {state['max_points']}. "
            "Якщо частини немає — 0 за неї. bonus_score — лише за умову з розділу бонусів, "
            "яка виконана саме в цьому блоці (не дублюй бонус, який стосується іншого завдання).\n"
            "Фідбек українською, конкретний: що добре, що виправити.\n\n"
            f"РУБРИКА:\n{state['rubric_context']}\n\n"
            f"ТЕХНІЧНИЙ АНАЛІЗ ВІД АГЕНТА-АНАЛІТИКА:\n{state.get('analysis', '')}"
        )
        if state.get("review_notes"):
            system += (
                f"\n\nПОПЕРЕДНЯ ОЦІНКА:\n{json.dumps(state.get('grade'), ensure_ascii=False)}\n"
                f"ЗАУВАЖЕННЯ РЕЦЕНЗЕНТА (виправ їх):\n{state['review_notes']}"
            )

        code = (state.get("code") or "")[:MAX_CODE_CHARS] or "[код відсутній]"
        parts: list[dict] = [{"type": "text", "text": (
            f"Оціни блок: {state['task_name']} (макс. {state['max_points']} б.)\n\n"
            f"КОД СТУДЕНТА:\n```python\n{code}\n```\n\n"
            f"ТЕКСТ СТУДЕНТА:\n{state.get('text') or '[відсутній]'}\n\n"
            f"ГРАФІКІВ: {len(state.get('images') or [])}"
        )}]
        for img in (state.get("images") or [])[:8]:
            parts.append({"type": "image_url",
                          "image_url": {"url": f"data:{img['mime_type']};base64,{img['base64_data']}"}})

        result: TaskEvaluation = grader.invoke([SystemMessage(content=system), HumanMessage(content=parts)])
        g = result.model_dump()
        for key in ("code_score", "text_score", "graphs_score", "bonus_score"):
            g[key] = max(0, int(g.get(key) or 0))
        return {"grade": g, "attempts": state.get("attempts", 0) + 1}

    def review(state: GradeState) -> dict:
        g = state["grade"]
        base = g["code_score"] + g["text_score"] + g["graphs_score"]

        if base > state["max_points"]:  # детермінована перевірка, без LLM
            verdict = ReviewResult(approved=False, comments=(
                f"Сума базових балів {base} перевищує максимум {state['max_points']}. Перерахуй."))
        else:
            verdict = reviewer.invoke([
                SystemMessage(content=(
                    "Ти — агент-рецензент. Перевір оцінку колеги: чи бали відповідають рубриці та технічному "
                    "аналізу, чи не завищені/занижені, чи фідбек конкретний і українською. "
                    "Схвалюй, якщо суттєвих проблем немає; дрібниці не чіпай."
                )),
                HumanMessage(content=(
                    f"Завдання: {state['task_name']} (макс. {state['max_points']} б.)\n\n"
                    f"РУБРИКА:\n{state['rubric_context']}\n\n"
                    f"КОД СТУДЕНТА:\n```python\n{(state.get('code') or '[відсутній]')[:MAX_CODE_CHARS]}\n```\n\n"
                    f"АНАЛІЗ:\n{state.get('analysis', '')}\n\n"
                    f"ОЦІНКА:\n{json.dumps(g, ensure_ascii=False)}"
                )),
            ])

        history = list(state.get("history") or [])
        history.append({"attempt": state["attempts"], "grade": g,
                        "approved": verdict.approved, "comments": verdict.comments})
        logger.info("Рецензія %d для '%s': %s", state["attempts"], state["task_name"],
                    "схвалено" if verdict.approved else f"на доробку — {verdict.comments}")
        return {"approved": verdict.approved, "review_notes": verdict.comments, "history": history}

    def after_review(state: GradeState) -> str:
        if state["approved"] or state["attempts"] > MAX_REVISIONS:
            return END
        return "grade"

    # --- граф ---
    g = StateGraph(GradeState)
    g.add_node("retrieve", retrieve)
    g.add_node("analyze", analyze, retry_policy=OVERLOAD_RETRY)
    g.add_node("tools", ToolNode(TOOLS))
    g.add_node("grade", grade, retry_policy=OVERLOAD_RETRY)
    g.add_node("review", review, retry_policy=OVERLOAD_RETRY)

    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "analyze")
    g.add_conditional_edges("analyze", tools_condition, {"tools": "tools", END: "grade"})
    g.add_edge("tools", "analyze")
    g.add_edge("grade", "review")
    g.add_conditional_edges("review", after_review, {"grade": "grade", END: END})
    return g.compile()


def grade_task(task_name: str, max_points: int, task_data: dict[str, Any], rubric_query: str = "") -> GradeState:
    """Запускає граф для одного завдання і повертає фінальний стан."""
    graph = build_graph()
    return graph.invoke(
        {
            "task_name": task_name,
            "rubric_query": rubric_query,
            "max_points": max_points,
            "code": task_data.get("code", ""),
            "text": task_data.get("text", ""),
            "images": task_data.get("images", []),
        },
        config={"recursion_limit": 40, "run_name": f"grade: {task_name}",
                "metadata": {"model": MODEL, "task": task_name}},
    )
