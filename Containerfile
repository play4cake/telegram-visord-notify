# EN: telegram-visord-notify: core and relay - one image, the command picks the role (core | relay).
#   Build:
#     podman build -t localhost/telegram-visord-notify .
#     docker build -t telegram-visord-notify -f Containerfile .
#   The tests (except the live Redis one) run during the build: if they fail, there is no image. No PyPI dependencies.
# RU: telegram-visord-notify: ядро и ретранслятор - один образ, роль выбирает команда (core | relay).
#   Сборка:
#     podman build -t localhost/telegram-visord-notify .
#     docker build -t telegram-visord-notify -f Containerfile .
#   Тесты (кроме живого Redis) идут во время сборки: упали - образа нет. Зависимостей из PyPI нет.
FROM docker.io/library/python:3.15-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=UTC

WORKDIR /app
COPY telegram_visord ./telegram_visord
COPY client ./client
COPY tests ./tests
RUN python -m unittest -q && rm -rf tests client

# EN: 65534 = nobody: only /data (the relay queue) needs to be writable.
# RU: 65534 = nobody: запись нужна только в /data (очередь ретранслятора).
USER 65534:65534
EXPOSE 9890/tcp 9891/tcp
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-m", "telegram_visord", "healthcheck"]
ENTRYPOINT ["python", "-m", "telegram_visord"]
CMD ["core"]
