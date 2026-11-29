"""Схеми структурованих відповідей LLM (Pydantic)."""

from pydantic import BaseModel, Field


class TaskEvaluation(BaseModel):
    """Оцінка одного завдання від агента-оцінювача."""
    code_score: int = Field(description="Оцінка за код. Якщо коду не вимагалося, постав 0.")
    text_score: int = Field(description="Оцінка за текст/обґрунтування. Якщо тексту не вимагалося, постав 0.")
    graphs_score: int = Field(description="Оцінка за графіки. Якщо графіків не вимагалося, постав 0.")
    bonus_score: int = Field(default=0, description="Бонусні бали, якщо виконані додаткові умови з рубрики.")
    feedback: str = Field(description="Стислий, конструктивний коментар викладача українською мовою: "
                                      "що зроблено добре, що треба покращити.")


class ReviewResult(BaseModel):
    """Вердикт агента-рецензента."""
    approved: bool = Field(description="true, якщо оцінка обґрунтована і відповідає рубриці")
    comments: str = Field(description="Що саме виправити в оцінці або фідбеку (українською). Порожньо, якщо схвалено.")
