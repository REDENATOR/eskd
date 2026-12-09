import tempfile
import gradio as gr
import pandas as pd

from learning import (
    PART_TYPES,
    delete_work,
    export_dataset_file,
    get_rules_text,
    get_stats_markdown,
    get_works_dataframe,
    save_rules_from_text,
    save_work,
)
from main import DEFAULT_MODEL, analyze_drawing, ensure_ollama_ready


def process_file(image_path, part_type, progress=gr.Progress()):
    if not image_path:
        raise gr.Error("Сначала загрузите изображение чертежа!")

    def on_progress(fraction: float, desc: str):
        progress(fraction, desc=desc)

    df = analyze_drawing(
        image_path,
        model_name=DEFAULT_MODEL,
        progress_cb=on_progress,
        part_type=part_type,
    )

    # Сохраняем во временный Excel-файл для скачивания
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    tmp.close()
    df.to_excel(tmp.name, index=False)
    return df, tmp.name, df.copy()


def export_edited_table(df: pd.DataFrame):
    """Сохраняет Excel после ручных правок инженера в таблице."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx")
    tmp.close()
    df.to_excel(tmp.name, index=False)
    return tmp.name


def handle_save_work(image_path, part_type, work_title, df: pd.DataFrame, note: str, raw_df, filter_type):
    """Сохраняет исправленную работу в SQLite-базу обучения."""
    status = save_work(
        image_path=image_path,
        df=df,
        part_type=part_type,
        title=work_title,
        note=note,
        raw_df=raw_df,
    )
    return (
        status,
        "",
        "",
        get_rules_text(),
        get_stats_markdown(),
        get_works_dataframe(filter_type),
    )


def handle_delete_work(work_id, filter_type):
    status = delete_work(work_id)
    return status, "", get_stats_markdown(), get_works_dataframe(filter_type)


def handle_filter_works(filter_type):
    return get_works_dataframe(filter_type)


def handle_save_rules(rules_text: str):
    status = save_rules_from_text(rules_text)
    return status, get_rules_text(), get_stats_markdown()


with gr.Blocks(title="ЕСКД ИИ-Агент") as demo:
    gr.Markdown("## Распознавание конструктивных элементов чертежа (ЕСКД)")
    raw_prediction_state = gr.State(None)

    with gr.Tabs():
        with gr.Tab("Распознавание чертежа"):
            with gr.Row():
                with gr.Column(scale=1):
                    img_input = gr.Image(type="filepath", label="Загрузите чертеж (.jpg / .png)")
                    part_type_select = gr.Dropdown(
                        choices=PART_TYPES,
                        value=PART_TYPES[0],
                        label="Тип детали (для подбора похожих работ из базы)",
                    )
                    run_btn = gr.Button("Распознать чертеж", variant="primary")

                with gr.Column(scale=2):
                    table_output = gr.Dataframe(
                        label="Результат (можно редактировать ячейки, добавлять и удалять строки)",
                        interactive=True,
                    )
                    with gr.Row():
                        save_btn = gr.Button("Обновить Excel после правок")
                        file_output = gr.File(label="Скачать таблицу (.xlsx)")

                    gr.Markdown("### Сохранить работу в базу обучения")
                    with gr.Row():
                        work_title_input = gr.Textbox(
                            label="Название работы / детали (необязательно)",
                            placeholder="Например: Вал-шестерня КФБН 000001",
                        )
                        note_input = gr.Textbox(
                            label="Замечание / правило для модели (необязательно)",
                            placeholder="Например: не путай длины с диаметрами Ø",
                        )
                    learn_btn = gr.Button("Сохранить работу в базу (обучить агента)", variant="secondary")
                    learn_status = gr.Markdown()

        with gr.Tab("База работ (SQLite)"):
            stats_md = gr.Markdown(value=get_stats_markdown)

            with gr.Row():
                works_filter = gr.Dropdown(
                    choices=PART_TYPES,
                    value=PART_TYPES[0],
                    label="Фильтр по типу детали",
                )
                refresh_works_btn = gr.Button("Обновить список")

            works_table = gr.Dataframe(
                value=lambda: get_works_dataframe(PART_TYPES[0]),
                label="Сохранённые эталонные работы",
                interactive=False,
            )

            with gr.Row():
                delete_id_input = gr.Textbox(
                    label="ID работы для удаления",
                    placeholder="Например: 3",
                    scale=1,
                )
                delete_work_btn = gr.Button("Удалить работу", variant="stop", scale=1)
                export_ds_btn = gr.Button("Экспортировать датасет (.jsonl) для LoRA", scale=2)

            delete_status = gr.Markdown()
            dataset_file_output = gr.File(label="Скачать датасет (.jsonl)")

            gr.Markdown("### Активные правила инженера")
            rules_box = gr.Textbox(
                label="Правила (по одному на строку — применяются к каждому чертежу)",
                lines=8,
                value=get_rules_text,
            )
            save_rules_btn = gr.Button("Сохранить правила", variant="primary")
            rules_status = gr.Markdown()

    run_btn.click(
        fn=process_file,
        inputs=[img_input, part_type_select],
        outputs=[table_output, file_output, raw_prediction_state],
    )
    save_btn.click(
        fn=export_edited_table,
        inputs=[table_output],
        outputs=[file_output],
    )
    learn_btn.click(
        fn=handle_save_work,
        inputs=[
            img_input,
            part_type_select,
            work_title_input,
            table_output,
            note_input,
            raw_prediction_state,
            works_filter,
        ],
        outputs=[
            learn_status,
            work_title_input,
            note_input,
            rules_box,
            stats_md,
            works_table,
        ],
    )
    works_filter.change(
        fn=handle_filter_works,
        inputs=[works_filter],
        outputs=[works_table],
    )
    refresh_works_btn.click(
        fn=handle_filter_works,
        inputs=[works_filter],
        outputs=[works_table],
    )
    delete_work_btn.click(
        fn=handle_delete_work,
        inputs=[delete_id_input, works_filter],
        outputs=[delete_status, delete_id_input, stats_md, works_table],
    )
    export_ds_btn.click(
        fn=export_dataset_file,
        inputs=[],
        outputs=[dataset_file_output],
    )
    save_rules_btn.click(
        fn=handle_save_rules,
        inputs=[rules_box],
        outputs=[rules_status, rules_box, stats_md],
    )

if __name__ == "__main__":
    # При запуске убеждаемся, что Ollama запущена и модель qwen3-vl:4b-instruct скачана
    ensure_ollama_ready(DEFAULT_MODEL)
    # inbrowser=True сам откроет вкладку в браузере при запуске
    demo.launch(inbrowser=True)
