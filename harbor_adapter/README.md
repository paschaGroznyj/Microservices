# augent-harbor

Адаптер, который запускает AuGent (agent_service) на задачах [Harbor](https://github.com/harbor-framework/harbor).

Harbor сам LLM не вызывает: он поднимает контейнер задачи, отдаёт инструкцию агенту и
после него запускает `tests/test.sh`, который пишет оценку в `/logs/verifier/reward.txt`.
Все запросы к модели делает agent_service через наших провайдеров.

## Как устроено

```
Harbor (venv на хосте) ── AuGentAgent.run()
   │  1. поднимает tool-bridge на bridge_host:<случайный порт> с токеном на этот прогон
   │  2. POST /eval/runs → agent_service (instruction, модель, bridge_url, bridge_token)
   │  3. опрашивает GET /eval/runs/{id}; при таймауте/отмене Harbor → POST .../cancel
   │  4. пишет trajectory.json (ATIF), augent_run.json, токены в AgentContext
   ▼
agent_service: изолированный цикл (без истории, журнала, БД, gateway), модели из
models_config.yaml, инструменты bash / read_file / write_file / edit_file
   │  каждый вызов инструмента → HTTP в tool-bridge
   ▼
tool-bridge → environment.exec / upload_file / download_file → контейнер задачи
```

## Установка

```bash
uv venv -p 3.12 ~/harbor-venv && source ~/harbor-venv/bin/activate
uv pip install harbor -e ./harbor_adapter
```

В `.env` сервиса: `EVAL_API_TOKEN=<длинный секрет>` и `docker compose up -d agent_service`.
Без токена маршруты `/eval/*` отвечают 404.

## Запуск

```bash
export AUGENT_EVAL_TOKEN=<тот же секрет>
harbor run -p path/to/task-or-dataset \
  -a augent_harbor:AuGentAgent -m augent/<тег модели> \
  --ak augent_url=http://127.0.0.1:9001 \
  --ak bridge_host=172.28.0.1
```

- `-m`: тег, алиас или имя модели провайдера из `models_config.yaml`, префикс `augent/`
  отбрасывается. Неизвестная модель даёт ошибку, без подмены на модель по умолчанию.
- `bridge_host`: адрес, на котором слушает bridge и по которому его видит контейнер
  agent_service. Для сети catchPM это шлюз `172.28.0.1`. Не ставить `0.0.0.0`.
  Если адреса для прослушивания и для agent_service разные, второй задаётся
  `--ak bridge_public_host=...`.
- Прочие `--ak`: `reasoning_level`, `max_steps` (100), `run_timeout_sec` (3600),
  `poll_interval_sec` (2).

## Ограничения

- Прогоны хранятся в памяти agent_service: рестарт сервиса обрывает текущие.
- Инструменты агента в eval только четыре: shell и файлы в контейнере задачи. Наши
  workspace, БД, почта, push, веб-поиск в прогон не попадают.
- Стоимость (`cost_usd`) не считается: в Harbor уходят только токены.
