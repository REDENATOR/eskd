import tempfile
import gradio as gr
import pandas as pd

from learning import (
    get_rules_text,
    get_stats_markdown,
    save_correction,
    save_rules_from_text,
)
from main import DEFAULT_MODEL, analyze_drawing, ensure_ollama_ready


def process_file(image_path, progress=gr.Progress()):
    if not image_path:
        raise gr.Error("Сначала загрузите изображение чертежа!")

    def on_progress(fraction: float, desc: str):
        progress(fraction, desc=desc)

    df = analyze_drawing(image_path, model_name=DEFAULT_MODEL, progress_cb=on_progress)

    # Сохраняем во временный Excel-файл для скачивания
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    tmp.close()
    df.to_excel(tmp.name, index=False)
    return df, tmp.name


def export_edited_table(df: pd.DataFrame):
    """Сохраняет Excel после ручных правок инженера в таблице."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    tmp.close()
    df.to_excel(tmp.name, index=False)
    return tmp.name


def handle_save_correction(image_path, df: pd.DataFrame, note: str):
    """Сохраняет исправленную таблицу и замечание в локальную базу обучения."""
    status = save_correction(image_path=image_path, df=df, note=note)
    return status, "", get_rules_text(), get_stats_markdown()


def handle_save_rules(rules_text: str):
    status = save_rules_from_text(rules_text)
    return status, get_rules_text(), get_stats_markdown()


with gr.Blocks(title="ЕСКД ИИ-Агент") as demo:
    gr.Markdown("## Распознавание конструктивных элементов чертежа (ЕСКД)")

    with gr.Tabs():
        with gr.Tab("Распознавание чертежа"):
            with gr.Row():
                with gr.Column(scale=1):
                    img_input = gr.Image(type="filepath", label="Загрузите чертеж (.jpg / .png)")
                    run_btn = gr.Button("Распознать чертеж", variant="primary")

                with gr.Column(scale=2):
                    table_output = gr.Dataframe(
                        label="Результат (можно редактировать ячейки, добавлять и удалять строки)",
                        interactive=True
                    )
                    with gr.Row():
                        save_btn = gr.Button("Обновить Excel после правок")
                        file_output = gr.File(label="Скачать таблицу (.xlsx)")

                    gr.Markdown("### Обучение на правках")
                    note_input = gr.Textbox(
                        label="Замечание / правило для модели (необязательно)",
                        placeholder="Например: не путай линейные длины с диаметрами Ø; у этого вала макс. диаметр 36 мм"
                    )
                    learn_btn = gr.Button("Запомнить правки (обучить агента)", variant="secondary")
                    learn_status = gr.Markdown()

        with gr.Tab("База обучения"):
            stats_md = gr.Markdown(value=get_stats_markdown)
            rules_box = gr.Textbox(
                label="Активные правила инженера (по одному на строку — можно редактировать и добавлять)",
                lines=10,
                value=get_rules_text
            )
            save_rules_btn = gr.Button("Сохранить правила", variant="primary")
            rules_status = gr.Markdown()

    run_btn.click(
        fn=process_file,
        inputs=[img_input],
        outputs=[table_output, file_output]
    )
    save_btn.click(
        fn=export_edited_table,
        inputs=[table_output],
        outputs=[file_output]
    )
    learn_btn.click(
        fn=handle_save_correction,
        inputs=[img_input, table_output, note_input],
        outputs=[learn_status, note_input, rules_box, stats_md]
    )
    save_rules_btn.click(
        fn=handle_save_rules,
        inputs=[rules_box],
        outputs=[rules_status, rules_box, stats_md]
    )

if __name__ == "__main__":
    # При запуске убеждаемся, что Ollama запущена и модель qwen3-vl:4b-instruct скачана
    ensure_ollama_ready(DEFAULT_MODEL)
    # inbrowser=True сам откроет вкладку в браузере при запуске
    demo.launch(inbrowser=True)
