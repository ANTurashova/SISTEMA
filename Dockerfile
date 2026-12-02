# Образ бота и сайта SISTEMA (один образ, разные команды в docker-compose.yml).

# 1. Официальный Codex CLI из npm. Берём из пакета только самостоятельный бинарник
#    (вместе со встроенными bwrap и rg) — Node.js в итоговом образе не нужен.
FROM node:20-bookworm-slim AS codex
ARG CODEX_VERSION=0.170.0
RUN npm install -g @openai/codex@${CODEX_VERSION} \
 && cp -a /usr/local/lib/node_modules/@openai/codex/node_modules/@openai/codex-linux-*/vendor/*-unknown-linux-musl /opt/codex \
 && /opt/codex/bin/codex --version

# 2. Официальный Claude Code CLI из npm: при установке он кладёт самостоятельный бинарник.
FROM node:22-bookworm-slim AS claude
ARG CLAUDE_VERSION=2.1.329
RUN npm install -g @anthropic-ai/claude-code@${CLAUDE_VERSION} \
 && mkdir /opt/claude \
 && cp /usr/local/lib/node_modules/@anthropic-ai/claude-code/bin/claude.exe /opt/claude/claude \
 && /opt/claude/claude --version

# 3. Python-приложение.
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DISABLE_UPDATES=1 \
    PATH="/opt/codex/codex-path:${PATH}"

# Инструменты для команд модели: скачивание из интернета, работа с проектами в sandbox, ffmpeg
# (видео и звук). Остальное агенты ставят сами в папку инструментов сферы (.tools/).
# bubblewrap и socat — «коробка» Claude Code для команд модели. bwrap убран из общего PATH:
# Codex предпочитает системный bwrap своему встроенному, а системный внутри Docker не может
# смонтировать /proc — и у Codex не выполняется ни одна команда. Claude получает его через PATH
# своего процесса (bot/llm/claude.py, CLAUDE_BIN_DIR).
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl git bubblewrap socat ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /opt/claude-bin && mv /usr/bin/bwrap /opt/claude-bin/bwrap

COPY --from=codex /opt/codex /opt/codex
RUN ln -s /opt/codex/bin/codex /usr/local/bin/codex
COPY --from=claude /opt/claude /opt/claude
RUN ln -s /opt/claude/claude /usr/local/bin/claude

# Библиотеки CUDA 12 для расшифровки голосовых на видеокарте (faster-whisper → CTranslate2).
# Нужны только процессу расшифровки: путь к ним он получает сам (bot/speech.py), в общий
# LD_LIBRARY_PATH они не добавляются. Без видеокарты расшифровка идёт на процессоре.
RUN pip install --retries 10 --timeout 60 "nvidia-cublas-cu12>=12.4,<13" "nvidia-cudnn-cu12>=9,<10"

COPY requirements.txt requirements-agents.txt /app/
RUN pip install --retries 10 --timeout 60 -r /app/requirements.txt -r /app/requirements-agents.txt

COPY sistema_django /app/sistema_django
WORKDIR /app/sistema_django
