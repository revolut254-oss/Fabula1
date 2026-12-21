#!/bin/bash
# Double-click this file in Finder. On first run Terminal shows dependency setup.
cd -- "$(dirname -- "$0")" || exit 1
export PATH="/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
echo "Фабула · локальный запуск"
fail() {
  printf '\nОшибка: %s\n' "$1"
  printf 'Нажмите Enter, чтобы закрыть окно.\n'
  read -r _
  exit 1
}
command -v python3 >/dev/null 2>&1 || fail "Python 3 не найден. Установите Python через Homebrew."
if [ ! -x ".venv/bin/python" ]; then
  echo "Первый запуск: создаю окружение Python..."
  python3 -m venv .venv || fail "Не удалось создать виртуальное окружение."
fi
if ! .venv/bin/python -c 'import pymupdf, PIL' >/dev/null 2>&1; then
  echo "Первый запуск: устанавливаю зависимости (требуется интернет)..."
  .venv/bin/python -m pip install -r requirements.txt || fail "Не удалось установить зависимости. Проверьте подключение и версию Python."
fi
if command -v ollama >/dev/null 2>&1; then
  if ! ollama list >/dev/null 2>&1; then
    echo "Запускаю локальную Ollama..."
    mkdir -p data
    OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 nohup ollama serve > data/ollama.log 2>&1 </dev/null &
    for n in 1 2 3 4 5; do
      sleep 1
      ollama list >/dev/null 2>&1 && break
    done
  fi
else
  echo "Ollama не найдена. PDF/XML всё равно доступны; фабула потребует ручной проверки."
fi
echo "Открываю браузер. Не закрывайте это окно во время обработки."
.venv/bin/python app.py --open
status=$?
if [ "$status" -ne 0 ]; then fail "Не удалось запустить Фабулу (код $status)."; fi
