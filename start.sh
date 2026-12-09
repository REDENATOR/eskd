#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
MODEL="qwen3-vl:4b-instruct"

echo "===================================================="
echo "  ЕСКД ИИ-Агент — автоматическая настройка и запуск "
echo "===================================================="

# 1. Python
if ! command -v python3 >/dev/null 2>&1; then
    echo "Ошибка: python3 не найден. Установите Python 3.10+ и повторите запуск."
    exit 1
fi

# 2. Ollama
if ! command -v ollama >/dev/null 2>&1; then
    echo "Ollama не найдена. Устанавливаю Ollama..."
    if [[ "$(uname -s)" == "Linux" ]]; then
        curl -fsSL https://ollama.com/install.sh | sh
    else
        echo "Установите Ollama с https://ollama.com/download и повторите запуск."
        exit 1
    fi
fi

# 3. Сервер Ollama и модель
if ! curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    echo "Запускаю сервер Ollama в фоне..."
    nohup ollama serve >/dev/null 2>&1 &
    for _ in $(seq 1 30); do
        sleep 1
        if curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
            break
        fi
    done
fi

if ! ollama list | grep -q "$MODEL"; then
    echo "Скачиваю модель $MODEL..."
    ollama pull "$MODEL"
fi

# 4. Виртуальное окружение и зависимости
if [ ! -x "venv/bin/python" ]; then
    echo "Создаю виртуальное окружение..."
    python3 -m venv venv
fi

echo "Проверяю и устанавливаю зависимости..."
venv/bin/python -m pip install --upgrade pip --quiet
venv/bin/python -m pip install -r requirements.txt

# 5. Запуск приложения
echo "Запускаю приложение..."
exec venv/bin/python app.py
