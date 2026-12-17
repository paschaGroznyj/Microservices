# Ключ шифрования vault.user_secrets в Infisical

## Что реализовано

Auth и agent получают один и тот же keyring через HTTPS непосредственно при
**запуске процесса**, до подключения к БД/Kafka и до приёма запросов. При сборке
образов секреты не запрашиваются и не передаются в build args или Docker layers.
Общий загрузчик — `secrets_runtime`; в образах расположен вне `/app`, поэтому
bind mount исходников сервиса его не скрывает.

Протокол: Universal Auth `POST /api/v1/auth/universal-auth/login`, затем
`GET /api/v4/secrets/{secretName}` с `projectId`, `environment`, `secretPath`,
`type=shared`. Нужен актуальный Infisical с v4 Secrets API; автоматического
отката на deprecated v3 нет. SDK и новые runtime-зависимости не требуются.

Режим включается через `USER_SECRETS_BACKEND=infisical` или непустой
`INFISICAL_URL`. В этом режиме Infisical — единственный источник: ошибка
авторизации/сети/формата ключа прерывает startup, **fallback на env запрещён**.
Старый env-режим сохранён для совместимости и тестов, если Infisical не настроен.

## Настройка

1. В отдельном проекте/окружении Infisical создайте secret **USER_SECRETS_KEYS**,
   например по пути `/augent`. При первом переходе положите туда **текущий**
   USER_SECRETS_KEYS, а если он пуст — текущий FERNET_KEY. Генерация другого ключа
   при миграции сделает существующие строки нечитаемыми. Миграция БД не нужна.
2. Создайте Machine Identity с Universal Auth. Дайте только право читать
   конкретный секрет/путь в нужном окружении. Для сервисов можно создать разные
   identities, читающие один и тот же keyring; штатный Compose использует общую.
3. Уберите USER_SECRETS_KEYS и FERNET_KEY из production .env и любого inherited
   окружения деплоера. В Compose они останутся пустыми полями; их **значений** не
   будет ни в Docker Config.Env, ни в окружении Python.
4. Добавьте несекретные параметры (пример; UUID замените реальными):

```dotenv
USER_SECRETS_BACKEND=infisical
INFISICAL_URL=https://app.infisical.com
INFISICAL_PROJECT_ID=your-project-id
INFISICAL_ENV=prod
INFISICAL_SECRET_PATH=/augent
INFISICAL_SECRET_NAME=USER_SECRETS_KEYS
INFISICAL_CLIENT_ID=your-machine-client-id
INFISICAL_CLIENT_SECRET_FILE=/run/credentials/infisical-client-secret
INFISICAL_TIMEOUT_SECONDS=10
```

INFISICAL_URL — HTTPS origin без `/api`, query, userinfo или fragment. Для EU
или self-hosted укажите свой origin. TLS проверяется всегда. Для внутреннего УЦ
задайте INFISICAL_CA_BUNDLE (путь внутри контейнера) и отдельно смонтируйте CA.
Proxy-переменные окружения не используются (`trust_env=False`); нужен прямой
доступ к Infisical. Редиректы не выполняются, чтобы не пересылать credentials.

### Bootstrap без client secret в Docker env

Machine Identity тоже требует credential. Пример override (файл вне git),
монтирующий **предварительно доставленный** credential из RAM-backed каталога:

```yaml
services:
  auth_service:
    volumes:
      - /run/augent-credentials:/run/credentials:ro
  agent_service:
    volumes:
      - /run/augent-credentials:/run/credentials:ro
```

Деплой-система должна доставить файл infisical-client-secret до запуска
контейнеров. Права чтения — только service UID (auth 1500, agent 1002), например
через ACL. Скрипт доставки/управление identity в этот PR не входят. Проверяйте,
что `/run/augent-credentials` действительно расположен на tmpfs: сам bind mount
не делает хранилище RAM-backed. Обычные Compose secrets из `file:` тоже **не**
гарантируют хранения только в RAM. Tmpfs может попадать в swap: для требований
«никакого диска» нужны отключённый swap или его надёжное шифрование.

Альтернатива: INFISICAL_CLIENT_SECRET через окружение. Это допустимо, но
bootstrap credential будет виден в docker inspect. Не задавайте одновременно
CLIENT_SECRET и CLIENT_SECRET_FILE. Секретный файл загрузчик не создаёт,
не изменяет и не удаляет — его жизненным циклом управляет деплой-система.

### Сборка и запуск

Нужен Docker Compose с поддержкой `build.additional_contexts` (как уже у gateway).

```bash
docker compose -f docker-compose.yml -f compose.infisical.yml up -d --build auth_service agent_service
docker compose logs --tail 50 auth_service agent_service
```

При ручной сборке обязателен именованный контекст:

```bash
docker buildx build --build-context secrets_runtime=./secrets_runtime \
  -f auth_service/Dockerfile --target prod --load -t augent-auth:infisical auth_service
docker buildx build --build-context secrets_runtime=./secrets_runtime \
  -f agent_service/Dockerfile --target prod --load -t augent-agent:infisical agent_service
```

При локальном запуске Python добавьте корень репозитория в PYTHONPATH вместе с
корнем соответствующего сервиса. В Docker это настраивается автоматически.

## Жизненный цикл и отказы

- Ключи остаются в объектах Fernet/MultiFernet в памяти каждого процесса.
  Нет дискового cache, env mutation, Redis/DB cache или фоновой синхронизации.
- Токен Universal Auth и bootstrap используются только для загрузки. Токен не
  продлевается: после startup сетевые запросы к Infisical не нужны.
- Временные transport-ошибки, HTTP 429/500/502/503/504: до трёх попыток каждого
  запроса с задержкой 0.25/0.5 с; timeout применяется к HTTP-операциям, а не как
  строгий общий deadline startup. 401/403/404 и редиректы не повторяются.
- Недоступен Infisical при старте — процесс не начинает обслуживать запросы;
  Docker restart policy повторит запуск. Production auth запускается без
  Uvicorn `--reload`: иначе supervisor остаётся жив после падения startup, и
  Docker не перезапускает контейнер. После успешного старта недоступность
  Infisical не мешает использованию уже загруженных ключей.
- В логи ошибок не передаются response body, ключи, токены или credentials.
  Не включайте HTTP wire/body logging, дампы локальных переменных или core dump
  в production: секреты неизбежно присутствуют в памяти. Python не гарантирует
  zeroization строк/байтов после освобождения.
- Смена значения в Infisical или отзыв identity **не стирает** уже загруженный
  ключ из живого процесса. Для применения изменений нужен перезапуск.

## Безопасная ротация

1. Сохраните резервную копию существующего keyring отдельно от дампа БД.
2. Для rolling deployment сначала опубликуйте `OLD,NEW` и перезапустите **оба**
   сервиса: все процессы научатся читать NEW, запись пока остаётся OLD.
3. Опубликуйте `NEW,OLD` и снова перезапустите оба сервиса. Теперь новые записи
   шифруются NEW, а старые читаются OLD. Нельзя сразу переключить только auth:
   ещё не обновлённый agent не сможет читать новые записи.
4. Существующие строки автоматически не перешифровываются. До удаления OLD
   отдельно выполните контролируемую миграцию ciphertext, проверьте все строки
   и восстановление backup. Скрипт массовой ротации в эту ветку не входит.
5. Удалять OLD можно только после проверки миграции и политики старых backup.

## Границы защиты

Это защищает от утечки Fernet-ключа через .env, образ, git, Docker Config.Env
и отдельно украденный дамп БД. Это **не** защита от root/docker-admin работающего
хоста: он может читать память процессов или использовать bootstrap identity.
При требованиях защиты от администратора хоста нужен другой trust boundary
(например remote crypto/KMS или confidential computing), не только secret manager.
Также Infisical сам должен жить вне этого хоста и иметь независимые backups.
Никогда не удаляйте единственную копию старого Fernet-ключа.

## Проверки

```bash
PYTHONPATH=$PWD:$PWD/agent_service/app python -m pytest -q tests/test_secrets_runtime.py
PYTHONPATH=$PWD:$PWD/auth_service python -m pytest -q auth_service/tests
```

Protocol-тесты используют httpx.MockTransport: проверяют v4 URL/параметры,
Universal Auth, отказы, retries, отсутствие env mutation, совместимость
ciphertext auth → agent, ротацию и кэш. Для приёмки конкретной инсталляции
обязательно проверить живой Infisical с его ACL/CA/сетевыми правилами: credentials
этой инсталляции в разработке не использовались.

API reference:
- https://infisical.com/docs/api-reference/endpoints/secrets/read
- https://infisical.com/docs/api-reference/endpoints/universal-auth/login
