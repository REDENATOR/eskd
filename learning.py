import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "knowledge_base"
IMAGES_DIR = KB_DIR / "images"
RULES_FILE = KB_DIR / "rules.json"
EXAMPLES_FILE = KB_DIR / "examples.json"
DATASET_FILE = KB_DIR / "dataset.jsonl"

DEFAULT_RULES = [
    "Для «Наружная цилиндрическая поверхность», «Внутренняя цилиндрическая поверхность» и «Отверстие» бери ТОЛЬКО размеры со знаком диаметра Ø. Линейные длины (например 69, 79, 272) НЕ являются диаметрами!",
    "Для «Резьба» бери номинальный диаметр из обозначения резьбы со знаком M (например M12-6g -> 12).",
    "У деталей типа вал наружные ступени — это «Наружная цилиндрическая поверхность», а не внутренняя.",
    "Шпоночные пазы и канавки ищи в том числе на сечениях (А-А, Б-Б) и выносных элементах (В, I, II).",
    "Если на чертеже нет внутреннего цилиндра указанного диаметра — не выдумывай его."
]


def _ensure_dirs() -> None:
    KB_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)


def load_rules() -> List[str]:
    _ensure_dirs()
    if not RULES_FILE.exists():
        save_rules(DEFAULT_RULES)
        return list(DEFAULT_RULES)
    try:
        data = json.loads(RULES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(r).strip() for r in data if str(r).strip()]
    except Exception:
        pass
    return list(DEFAULT_RULES)


def save_rules(rules: List[str]) -> List[str]:
    _ensure_dirs()
    cleaned: List[str] = []
    seen = set()
    for r in rules:
        text = str(r).strip()
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)
    RULES_FILE.write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    return cleaned


def add_rule(rule: str) -> List[str]:
    text = rule.strip()
    rules = load_rules()
    if text and text not in rules:
        rules.append(text)
        save_rules(rules)
    return rules


def load_examples() -> List[Dict[str, Any]]:
    _ensure_dirs()
    if not EXAMPLES_FILE.exists():
        return []
    try:
        data = json.loads(EXAMPLES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _df_to_records(df: Optional[pd.DataFrame]) -> List[Dict[str, Any]]:
    if df is None or len(df) == 0:
        return []
    records: List[Dict[str, Any]] = []
    for _, row in df.iterrows():
        surface = str(row.get("Наименование поверхности", "")).strip()
        if not surface:
            continue
        nominal_raw = row.get("Номинальный размер, мм", "")
        try:
            nominal: Any = float(str(nominal_raw).replace(",", "."))
            if nominal.is_integer():
                nominal = int(nominal)
        except Exception:
            nominal = str(nominal_raw).strip()

        it_grade = str(row.get("Квалитет точности", "")).strip()
        roughness = str(row.get("Шероховатость, мкм", "")).strip()
        records.append({
            "surface_name": surface,
            "nominal_mm": nominal,
            "it_grade": it_grade,
            "roughness": roughness,
        })
    return records


def save_correction(
    image_path: Optional[str],
    df: Optional[pd.DataFrame],
    note: str = "",
) -> str:
    """Сохраняет исправленную таблицу в базу примеров, добавляет правило (если указано) и пишет запись в dataset.jsonl."""
    _ensure_dirs()
    records = _df_to_records(df)
    note_clean = (note or "").strip()

    if not records and not note_clean:
        return "Нечего сохранять: таблица пустая и замечание не указано."

    if note_clean:
        add_rule(note_clean)

    saved_image_rel: Optional[str] = None
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if image_path and os.path.isfile(image_path):
        ext = Path(image_path).suffix or ".png"
        dest_name = f"drawing_{timestamp}{ext}"
        dest_path = IMAGES_DIR / dest_name
        shutil.copy2(image_path, dest_path)
        saved_image_rel = f"images/{dest_name}"

    if records:
        examples = load_examples()
        example_entry = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "image": saved_image_rel,
            "note": note_clean,
            "features": records,
        }
        examples.append(example_entry)
        EXAMPLES_FILE.write_text(
            json.dumps(examples, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )

        # Также дописываем в dataset.jsonl для возможного будущего LoRA-дообучения
        dataset_entry = {
            "timestamp": example_entry["timestamp"],
            "image": saved_image_rel,
            "note": note_clean,
            "target": {"features": records},
        }
        with DATASET_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(dataset_entry, ensure_ascii=False) + "\n")

    rules_count = len(load_rules())
    examples_count = len(load_examples())
    parts = []
    if records:
        parts.append(f"сохранён эталонный пример ({len(records)} элементов)")
    if note_clean:
        parts.append("добавлено новое правило")
    return (
        f"Готово: {', '.join(parts)}. "
        f"Всего в базе: правил — {rules_count}, примеров — {examples_count}."
    )


def build_learning_context(max_examples: int = 3) -> str:
    """Формирует блок правил и последних эталонных примеров для подстановки в промпт."""
    rules = load_rules()
    examples = load_examples()

    sections: List[str] = []

    if rules:
        rules_text = "\n".join(f"- {r}" for r in rules)
        sections.append(f"ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА ИНЖЕНЕРА (соблюдай строго):\n{rules_text}")

    if examples and max_examples > 0:
        recent = examples[-max_examples:]
        ex_lines = ["ПРИМЕРЫ ПРАВИЛЬНОГО РАЗБОРА ЧЕРТЕЖЕЙ ИНЖЕНЕРОМ (ориентируйся на формат и точность):"]
        for idx, ex in enumerate(recent, start=1):
            feats = ex.get("features", [])[:10]
            summary = "; ".join(
                f"{f['surface_name']} {f['nominal_mm']} мм (IT{f.get('it_grade', '')}, {f.get('roughness', '')})"
                for f in feats
            )
            note = ex.get("note", "")
            line = f"Пример {idx}: {summary}"
            if note:
                line += f" | Замечание: {note}"
            ex_lines.append(line)
        sections.append("\n".join(ex_lines))

    return "\n\n".join(sections)


def get_rules_text() -> str:
    return "\n".join(load_rules())


def save_rules_from_text(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    saved = save_rules(lines)
    return f"Сохранено правил: {len(saved)}."


def get_stats_markdown() -> str:
    rules = load_rules()
    examples = load_examples()
    lines = [
        f"**Активных правил:** {len(rules)}  |  **Сохранённых эталонных чертежей:** {len(examples)}",
        f"Датасет для будущего LoRA-дообучения сохраняется автоматически в `knowledge_base/dataset.jsonl`.",
    ]
    if examples:
        lines.append("\n### Последние сохранённые примеры")
        for idx, ex in enumerate(reversed(examples[-5:]), start=1):
            ts = ex.get("timestamp", "")
            feats = ex.get("features", [])
            note = ex.get("note", "")
            preview = ", ".join(f"{f['surface_name']} {f['nominal_mm']}" for f in feats[:5])
            if len(feats) > 5:
                preview += f" и ещё {len(feats) - 5}"
            extra = f" — _{note}_" if note else ""
            lines.append(f"{idx}. `{ts}` ({len(feats)} эл.): {preview}{extra}")
    return "\n".join(lines)
