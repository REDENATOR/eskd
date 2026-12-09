import json
import os
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
KB_DIR = BASE_DIR / "knowledge_base"
IMAGES_DIR = KB_DIR / "images"
DB_FILE = KB_DIR / "eskd.db"
DATASET_FILE = KB_DIR / "dataset.jsonl"

# Старые JSON-файлы (для автоматической миграции, если уже были созданы)
LEGACY_RULES_FILE = KB_DIR / "rules.json"
LEGACY_EXAMPLES_FILE = KB_DIR / "examples.json"

PART_TYPES = [
    "Авто / Любая",
    "Вал / Вал-шестерня",
    "Корпус",
    "Втулка / Фланец",
    "Кронштейн / Пластина",
    "Другое",
]

DEFAULT_RULES = [
    "Для «Наружная цилиндрическая поверхность», «Внутренняя цилиндрическая поверхность» и «Отверстие» бери ТОЛЬКО размеры со знаком диаметра Ø. Линейные длины (например 69, 79, 272) НЕ являются диаметрами!",
    "Для «Резьба» бери номинальный диаметр из обозначения резьбы со знаком M (например M12-6g -> 12).",
    "У деталей типа вал наружные ступени — это «Наружная цилиндрическая поверхность», а не внутренняя.",
    "Шпоночные пазы и канавки ищи в том числе на сечениях (А-А, Б-Б) и выносных элементах (В, I, II).",
    "Если на чертеже нет внутреннего цилиндра указанного диаметра — не выдумывай его."
]


@contextmanager
def _get_conn():
    KB_DIR.mkdir(parents=True, exist_ok=True)
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        _init_db(conn)
        yield conn
    finally:
        conn.close()


def _init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_text TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS works (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            part_type TEXT NOT NULL,
            image_path TEXT,
            note TEXT,
            raw_json TEXT,
            corrected_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )

    # Миграция или первичное заполнение правил
    count_rules = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    if count_rules == 0:
        initial_rules = list(DEFAULT_RULES)
        if LEGACY_RULES_FILE.exists():
            try:
                legacy = json.loads(LEGACY_RULES_FILE.read_text(encoding="utf-8"))
                if isinstance(legacy, list) and legacy:
                    initial_rules = [str(r).strip() for r in legacy if str(r).strip()]
            except Exception:
                pass
        now = datetime.now().isoformat(timespec="seconds")
        for r in initial_rules:
            conn.execute(
                "INSERT OR IGNORE INTO rules (rule_text, created_at) VALUES (?, ?)",
                (r, now),
            )

    # Миграция старых примеров, если БД пустая, а examples.json существовал
    count_works = conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]
    if count_works == 0 and LEGACY_EXAMPLES_FILE.exists():
        try:
            legacy_ex = json.loads(LEGACY_EXAMPLES_FILE.read_text(encoding="utf-8"))
            if isinstance(legacy_ex, list):
                for idx, ex in enumerate(legacy_ex, start=1):
                    feats = ex.get("features", [])
                    conn.execute(
                        """
                        INSERT INTO works (title, part_type, image_path, note, raw_json, corrected_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"Импортированная работа #{idx}",
                            "Другое",
                            ex.get("image"),
                            ex.get("note", ""),
                            None,
                            json.dumps(feats, ensure_ascii=False),
                            ex.get("timestamp", datetime.now().isoformat(timespec="seconds")),
                        ),
                    )
        except Exception:
            pass

    conn.commit()


def load_rules() -> List[str]:
    with _get_conn() as conn:
        rows = conn.execute("SELECT rule_text FROM rules ORDER BY id ASC").fetchall()
        return [row["rule_text"] for row in rows]


def save_rules(rules: List[str]) -> List[str]:
    cleaned: List[str] = []
    seen = set()
    for r in rules:
        text = str(r).strip()
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)

    now = datetime.now().isoformat(timespec="seconds")
    with _get_conn() as conn:
        conn.execute("DELETE FROM rules")
        for text in cleaned:
            conn.execute(
                "INSERT INTO rules (rule_text, created_at) VALUES (?, ?)",
                (text, now),
            )
        conn.commit()
    return cleaned


def add_rule(rule: str) -> List[str]:
    text = rule.strip()
    if text:
        now = datetime.now().isoformat(timespec="seconds")
        with _get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO rules (rule_text, created_at) VALUES (?, ?)",
                (text, now),
            )
            conn.commit()
    return load_rules()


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


def _sync_dataset_jsonl() -> None:
    """Перезаписывает knowledge_base/dataset.jsonl из актуальных работ в SQLite."""
    with _get_conn() as conn:
        rows = conn.execute("SELECT * FROM works ORDER BY id ASC").fetchall()
    with DATASET_FILE.open("w", encoding="utf-8") as f:
        for row in rows:
            entry = {
                "id": row["id"],
                "title": row["title"],
                "part_type": row["part_type"],
                "timestamp": row["created_at"],
                "image": row["image_path"],
                "note": row["note"] or "",
                "model_before": json.loads(row["raw_json"]) if row["raw_json"] else None,
                "target": {"features": json.loads(row["corrected_json"])},
            }
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def save_work(
    image_path: Optional[str],
    df: Optional[pd.DataFrame],
    part_type: str = "Авто / Любая",
    title: str = "",
    note: str = "",
    raw_df: Optional[pd.DataFrame] = None,
) -> str:
    """Сохраняет эталонную работу (чертёж + исправленная таблица) в SQLite и обновляет dataset.jsonl."""
    records = _df_to_records(df)
    raw_records = _df_to_records(raw_df) if raw_df is not None else None
    note_clean = (note or "").strip()
    title_clean = (title or "").strip()
    norm_type = part_type if part_type and part_type != "Авто / Любая" else "Другое"

    if not records and not note_clean:
        return "Нечего сохранять: таблица пустая и замечание не указано."

    if note_clean:
        add_rule(note_clean)

    saved_image_rel: Optional[str] = None
    now_iso = datetime.now().isoformat(timespec="seconds")
    ts_file = datetime.now().strftime("%Y%m%d_%H%M%S")

    if image_path and os.path.isfile(image_path):
        ext = Path(image_path).suffix or ".png"
        dest_name = f"work_{ts_file}{ext}"
        KB_DIR.mkdir(parents=True, exist_ok=True)
        IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(image_path, IMAGES_DIR / dest_name)
        saved_image_rel = f"images/{dest_name}"
        if not title_clean:
            title_clean = Path(image_path).stem

    if not title_clean:
        title_clean = f"Работа от {datetime.now().strftime('%d.%m.%Y %H:%M')}"

    work_id = None
    if records:
        with _get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO works (title, part_type, image_path, note, raw_json, corrected_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title_clean,
                    norm_type,
                    saved_image_rel,
                    note_clean,
                    json.dumps(raw_records, ensure_ascii=False) if raw_records is not None else None,
                    json.dumps(records, ensure_ascii=False),
                    now_iso,
                ),
            )
            work_id = cur.lastrowid
            conn.commit()
        _sync_dataset_jsonl()

    with _get_conn() as conn:
        rules_count = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
        works_count = conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]

    parts = []
    if work_id is not None:
        parts.append(f"сохранена работа #{work_id} «{title_clean}» ({norm_type}, {len(records)} эл.)")
    if note_clean:
        parts.append("добавлено новое правило")
    return (
        f"Готово: {', '.join(parts)}. "
        f"Всего в БД: правил — {rules_count}, работ — {works_count}."
    )


def delete_work(work_id_raw: Any) -> str:
    try:
        work_id = int(str(work_id_raw).strip())
    except Exception:
        return "Укажите корректный числовой ID работы для удаления."

    with _get_conn() as conn:
        row = conn.execute("SELECT title, image_path FROM works WHERE id = ?", (work_id,)).fetchone()
        if not row:
            return f"Работа с ID {work_id} не найдена."
        conn.execute("DELETE FROM works WHERE id = ?", (work_id,))
        conn.commit()

    if row["image_path"]:
        img_file = KB_DIR / row["image_path"]
        if img_file.is_file():
            try:
                img_file.unlink()
            except Exception:
                pass

    _sync_dataset_jsonl()
    return f"Работа #{work_id} «{row['title']}» удалена из базы."


def get_works_dataframe(part_type_filter: str = "Авто / Любая") -> pd.DataFrame:
    with _get_conn() as conn:
        if part_type_filter and part_type_filter != "Авто / Любая":
            rows = conn.execute(
                "SELECT * FROM works WHERE part_type = ? ORDER BY id DESC",
                (part_type_filter,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM works ORDER BY id DESC").fetchall()

    table_rows = []
    for row in rows:
        feats = json.loads(row["corrected_json"]) if row["corrected_json"] else []
        preview = ", ".join(f"{f['surface_name']} {f['nominal_mm']}" for f in feats[:4])
        if len(feats) > 4:
            preview += f" (+{len(feats) - 4})"
        table_rows.append({
            "ID": row["id"],
            "Дата": row["created_at"].replace("T", " "),
            "Тип детали": row["part_type"],
            "Название": row["title"],
            "Элементов": len(feats),
            "Состав (кратко)": preview,
            "Замечание": row["note"] or "",
        })
    if not table_rows:
        return pd.DataFrame(
            columns=["ID", "Дата", "Тип детали", "Название", "Элементов", "Состав (кратко)", "Замечание"]
        )
    return pd.DataFrame(table_rows)


def build_learning_context(part_type: str = "Авто / Любая", max_examples: int = 3) -> str:
    """Подбирает правила и наиболее релевантные эталонные работы из SQLite для подстановки в промпт."""
    rules = load_rules()
    selected_works = []

    with _get_conn() as conn:
        if part_type and part_type != "Авто / Любая":
            matching = conn.execute(
                "SELECT * FROM works WHERE part_type = ? ORDER BY id DESC LIMIT ?",
                (part_type, max_examples),
            ).fetchall()
            selected_works.extend(matching)

            remaining = max_examples - len(selected_works)
            if remaining > 0:
                others = conn.execute(
                    "SELECT * FROM works WHERE part_type != ? ORDER BY id DESC LIMIT ?",
                    (part_type, remaining),
                ).fetchall()
                selected_works.extend(others)
        else:
            selected_works = conn.execute(
                "SELECT * FROM works ORDER BY id DESC LIMIT ?",
                (max_examples,),
            ).fetchall()

    sections: List[str] = []

    if part_type and part_type != "Авто / Любая":
        sections.append(f"ТИП ДЕТАЛИ НА ЧЕРТЕЖЕ: {part_type}.")

    if rules:
        rules_text = "\n".join(f"- {r}" for r in rules)
        sections.append(f"ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА ИНЖЕНЕРА (соблюдай строго):\n{rules_text}")

    if selected_works:
        ex_lines = ["ЭТАЛОННЫЕ РАБОТЫ ИЗ БАЗЫ ОБУЧЕНИЯ (ориентируйся на их точность и стиль):"]
        for idx, row in enumerate(selected_works, start=1):
            feats = json.loads(row["corrected_json"])[:10]
            summary = "; ".join(
                f"{f['surface_name']} {f['nominal_mm']} мм (IT{f.get('it_grade', '')}, {f.get('roughness', '')})"
                for f in feats
            )
            line = f"Работа {idx} [{row['part_type']} — {row['title']}]: {summary}"
            if row["note"]:
                line += f" | Замечание: {row['note']}"
            ex_lines.append(line)
        sections.append("\n".join(ex_lines))

    return "\n\n".join(sections)


def export_dataset_file() -> str:
    """Создаёт временный .jsonl файл для скачивания из интерфейса."""
    _sync_dataset_jsonl()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".jsonl")
    tmp.close()
    if DATASET_FILE.exists():
        shutil.copy2(DATASET_FILE, tmp.name)
    return tmp.name


def get_rules_text() -> str:
    return "\n".join(load_rules())


def save_rules_from_text(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    saved = save_rules(lines)
    return f"Сохранено правил: {len(saved)}."


def get_stats_markdown() -> str:
    with _get_conn() as conn:
        rules_count = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
        works_count = conn.execute("SELECT COUNT(*) FROM works").fetchone()[0]
        by_type = conn.execute(
            "SELECT part_type, COUNT(*) AS cnt FROM works GROUP BY part_type ORDER BY cnt DESC"
        ).fetchall()

    type_summary = ", ".join(f"{r['part_type']}: {r['cnt']}" for r in by_type) if by_type else "пока пусто"
    return (
        f"**База данных:** `knowledge_base/eskd.db` (SQLite)  |  "
        f"**Правил:** {rules_count}  |  **Эталонных работ:** {works_count}\n\n"
        f"**По типам деталей:** {type_summary}"
    )
