import io
import os
import shutil
import subprocess
import time
from typing import Callable, List, Literal, Optional

import ollama
import pandas as pd
from PIL import Image
from pydantic import BaseModel, Field

from gost import calculate_it_grade
from learning import build_learning_context

MAX_IMAGE_SIDE = 1536
DEFAULT_MODEL = "qwen3-vl:4b-instruct"


class SurfaceFeature(BaseModel):
    surface_name: Literal[
        "Наружная цилиндрическая поверхность",
        "Внутренняя цилиндрическая поверхность",
        "Плоская поверхность",
        "Лыска",
        "Паз",
        "Карман",
        "Отверстие",
        "Фаска",
        "Резьба",
        "Канавка"
    ] = Field(description="Выбери строго один из русских вариантов типа поверхности по ЕСКД")
    nominal_mm: float = Field(description="Номинальный размер в мм")
    upper_dev_mm: Optional[float] = Field(None, description="Верхнее предельное отклонение в мм (например 0.03 или 0)")
    lower_dev_mm: Optional[float] = Field(None, description="Нижнее предельное отклонение в мм (например -0.03 или 0)")
    fit_symbol: Optional[str] = Field(None, description="Обозначение поля допуска, если есть (например h7, H8)")
    roughness: Optional[str] = Field(None, description="Шероховатость поверхности (например Ra 1,6), если указана")


class DrawingExtraction(BaseModel):
    default_roughness: str = Field("Ra 6,3", description="Неуказанная шероховатость из правого верхнего угла чертежа")
    default_it_grade: str = Field("14", description="Квалитет неуказанных отклонений из техтребований (обычно 14)")
    features: List[SurfaceFeature]


def _find_ollama_exe() -> Optional[str]:
    exe = shutil.which("ollama")
    if exe:
        return exe
    if os.name == "nt":
        candidates = [
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
            os.path.join(os.environ.get("ProgramFiles", ""), "Ollama", "ollama.exe"),
        ]
        for path in candidates:
            if path and os.path.isfile(path):
                return path
    return None


def _is_ollama_running() -> bool:
    try:
        ollama.list()
        return True
    except Exception:
        return False


def _get_installed_models() -> set[str]:
    resp = ollama.list()
    models = getattr(resp, "models", None)
    if models is None and isinstance(resp, dict):
        models = resp.get("models", [])
    names = set()
    for item in models or []:
        name = getattr(item, "model", None) or getattr(item, "name", None)
        if name is None and isinstance(item, dict):
            name = item.get("model") or item.get("name")
        if name:
            names.add(name)
    return names


def ensure_ollama_ready(
    model_name: str = DEFAULT_MODEL,
    progress_cb: Optional[Callable[[float, str], None]] = None,
) -> None:
    """Проверяет, запущена ли Ollama, и при необходимости скачивает нужную модель."""
    if not _is_ollama_running():
        exe = _find_ollama_exe()
        if not exe:
            raise RuntimeError(
                "Ollama не найдена. Запустите проект через start.bat (Windows) или start.sh (Linux/macOS), "
                "либо установите Ollama вручную с https://ollama.com/download"
            )
        if progress_cb:
            progress_cb(0.05, "Запуск сервера Ollama...")
        print("Запуск сервера Ollama...")
        popen_kwargs = {
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
            )
        subprocess.Popen([exe, "serve"], **popen_kwargs)

        for _ in range(30):
            time.sleep(0.5)
            if _is_ollama_running():
                break
        else:
            raise RuntimeError("Не удалось дождаться запуска сервера Ollama (127.0.0.1:11434).")

    installed = _get_installed_models()
    target_variants = {model_name}
    if ":" not in model_name:
        target_variants.add(f"{model_name}:latest")

    if installed.isdisjoint(target_variants):
        print(f"Модель {model_name} не найдена локально. Начинаю загрузку...")
        if progress_cb:
            progress_cb(0.1, f"Скачивание модели {model_name}...")

        last_percent = -1
        for chunk in ollama.pull(model_name, stream=True):
            status = getattr(chunk, "status", None) or (chunk.get("status") if isinstance(chunk, dict) else "")
            completed = getattr(chunk, "completed", None) or (chunk.get("completed") if isinstance(chunk, dict) else 0) or 0
            total = getattr(chunk, "total", None) or (chunk.get("total") if isinstance(chunk, dict) else 0) or 0

            if total > 0:
                ratio = min(max(completed / total, 0.0), 1.0)
                percent = int(ratio * 100)
                if percent != last_percent:
                    last_percent = percent
                    print(f"\rЗагрузка {model_name}: {percent}% ({status})", end="", flush=True)
                    if progress_cb:
                        progress_cb(0.1 + 0.7 * ratio, f"Скачивание {model_name}: {percent}%")
            elif status and progress_cb:
                progress_cb(0.15, f"{model_name}: {status}")
        print(f"\nМодель {model_name} успешно загружена.")


def prepare_image(path: str, max_side: int) -> bytes:
    with Image.open(path) as img:
        img = img.convert("RGB")
        if max(img.size) > max_side:
            img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()


def analyze_drawing(
    image_path: str,
    model_name: str = DEFAULT_MODEL,
    progress_cb: Optional[Callable[[float, str], None]] = None,
    part_type: str = "Авто / Любая",
) -> pd.DataFrame:
    ensure_ollama_ready(model_name=model_name, progress_cb=progress_cb)

    if progress_cb:
        progress_cb(0.85, f"Анализ чертежа моделью {model_name}...")

    img_bytes = prepare_image(image_path, MAX_IMAGE_SIDE)

    learning_ctx = build_learning_context(part_type=part_type, max_examples=3)
    prompt = (
        "Ты инженер-технолог по ЕСКД. Внимательно изучи чертеж детали и перечисли РАЗНЫЕ "
        "основные конструктивные элементы (от 5 до 14 штук). "
        "ВАЖНО: для цилиндрических поверхностей и отверстий бери ТОЛЬКО диаметры со знаком Ø — "
        "НЕ бери линейные длины (например 69, 79, 272 и т.п.) как диаметры! "
        "Для наружных диаметров выбирай «Наружная цилиндрическая поверхность», для внутренних — "
        "«Внутренняя цилиндрическая поверхность» или «Отверстие», для резьб (M12 и др.) — «Резьба», "
        "для шпоночных пазов и канавок (в том числе на сечениях и выносных элементах) — «Паз» или «Канавка», "
        "для фасок — «Фаска», для плоскостей — «Плоская поверхность». "
        "Для каждого элемента укажи точный номинальный размер в мм, поле допуска (например h7, k6, H7, h9, N9, Js9) "
        "или числовые предельные отклонения, и шероховатость (например Ra 0.8, Ra 1.6, Ra 3.2). "
        "Также считай общую неуказанную шероховатость из правого верхнего угла и квалитет из техтребований. "
        "Квалитет сам не высчитывай — верни только точные значения с чертежа. "
        "Не повторяй одинаковые элементы."
    )
    if learning_ctx:
        prompt = f"{prompt}\n\n{learning_ctx}"

    response = ollama.chat(
        model=model_name,
        messages=[{
            "role": "user",
            "content": prompt,
            "images": [img_bytes]
        }],
        format=DrawingExtraction.model_json_schema(),
        options={
            "temperature": 0.15,
            "top_p": 0.9,
            "repeat_penalty": 1.15,
            "repeat_last_n": 128,
            "num_ctx": 8192,
            "num_predict": 1200,
            "num_thread": 6,
            "num_gpu": 0
        }
    )

    content = (response.message.content or "").strip()
    print("СЫРОЙ ОТВЕТ МОДЕЛИ:\n", content)
    if not content:
        raise RuntimeError(
            "Модель вернула пустой ответ. Попробуйте ещё раз или загрузите более чёткое изображение чертежа."
        )
    if content.startswith("```"):
        content = content.strip("`")
        if content.startswith("json"):
            content = content[4:].strip()
    raw_data = DrawingExtraction.model_validate_json(content)

    rows = []
    seen = set()
    for feat in raw_data.features:
        it_grade = calculate_it_grade(
            nominal=feat.nominal_mm,
            upper_dev=feat.upper_dev_mm,
            lower_dev=feat.lower_dev_mm,
            fit_symbol=feat.fit_symbol,
            default_grade=raw_data.default_it_grade
        )
        roughness = feat.roughness.strip() if feat.roughness and feat.roughness.strip() else raw_data.default_roughness

        key = (feat.surface_name, feat.nominal_mm, it_grade, roughness)
        if key in seen:
            continue
        seen.add(key)

        rows.append({
            "№ п/п": len(rows) + 1,
            "Наименование поверхности": feat.surface_name,
            "Номинальный размер, мм": feat.nominal_mm,
            "Квалитет точности": it_grade,
            "Шероховатость, мкм": roughness
        })

    if progress_cb:
        progress_cb(1.0, "Готово!")

    return pd.DataFrame(rows)
