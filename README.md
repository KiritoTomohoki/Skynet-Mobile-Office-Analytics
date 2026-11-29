# SkyNet · Полевой офис

Прототип для кейса «Аналитика мобильных офисов». Продавец записывает консультацию, сохраняет её без связи и открывает свой журнал. Руководитель загружает размеченную смену, проверяет сводку отказов и частых вопросов по исходным репликам и скачивает памятку для следующего выезда. [Описание кейса](https://aiskyhack.itmobc.ru/team-6941db672243d5f01d53/#case-6)

## Открыть в браузере

[Публичная демонстрация](https://kiritotomohoki.github.io/Skynet-Mobile-Office-Analytics/) открывается без входа. Переключатель над рабочей областью меняет учебный профиль.

- **Алина Сергеевна Морозова**, продавец мобильного офиса. Откройте «Мою смену» или «Мои визиты».
- **Дмитрий Андреевич Соколов**, руководитель выездных продаж. Откройте «Отчёт» за 29 ноября 2026 года. В отчёте открываются 72 учебных диалога. Выберите визит, чтобы задать вопрос и перейти к процитированной реплике. Можно также загрузить [пример смены](web/examples/mobile-office-shift.json) и скачать памятку.

Публичная версия работает в учебном режиме. Примеры открываются сразу, записи и импорт хранятся в браузере, новое аудио сохраняется с состоянием ожидания расшифровки. Для серверной синхронизации, Whisper и Kimi используется локальный запуск ниже.

## Локальный запуск с FastAPI

Нужен Python 3.11 или новее. Выполните в корне репозитория.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
SKYNET_DEMO_AUTH=1 RUN_APPROVED=0 SKYNET_CORS_ORIGINS=http://127.0.0.1:4173 \
  .venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

Во втором терминале из того же каталога запустите фронтенд.

```sh
python3 -m http.server 4173 --bind 127.0.0.1 --directory web
```

Откройте [интерфейс](http://127.0.0.1:4173/) и в «Подключении» выберите «Сервер SkyNet» с адресом `http://127.0.0.1:8000`. Для локальной проверки подходят следующие учебные токены.

| Роль | Токен |
| --- | --- |
| Продавец | `demo-seller-token` |
| Руководитель | `demo-manager-token` |

Для продавца заполните ID `seller-demo`, точку `snt-demo`, выезд `trip-demo-nov` и регион `snt-leningrad`. Руководитель может загрузить [пример смены](web/examples/mobile-office-shift.json) через «Загрузить расшифровки смены». Выберите в отчёте дату 29.11.2026. [Контракт API](contracts/README.md) · [Swagger](http://127.0.0.1:8000/docs)

Для новой аудиозаписи установите `ffmpeg` и `whisper-cli`, задайте `WHISPER_MODEL` с путём к многоязычной модели whisper.cpp и запустите сервер с этим окружением. Расшифровка без разметки говорящих сохраняет роль `unknown`. Визиты, ожидающие ASR, можно вернуть в очередь командой `.venv/bin/python -m server.worker --db .local/visits.sqlite3 --retry-asr --once`.

## Дополнительно. Один платный совет Kimi

Выполняет владелец ключа в терминале бэкенда. Команда запрашивает ключ без отображения, открывает окно на 20 минут и резервирует одну попытку по публичному лимиту контекста Decart. Если для этого проекта уже ведётся журнал, задайте `KIMI_LEDGER` с его абсолютным путём и `SKYNET_KIMI_RUN_ID` с идентификатором действующего резерва. Использованный резерв остаётся в журнале для учёта попыток. [Бюджет и эксперимент](optimizer/README.md)

```sh
export ROUTERAI_API_KEY="$(.venv/bin/python -c 'import getpass; print(getpass.getpass("Ключ RouterAI "))')"
export RUN_APPROVED=1 ROUTERAI_INPUT_BOUND=provider_context ROUTERAI_REASONING_EFFORT=low
export RUN_APPROVED_UNTIL="$(.venv/bin/python -c 'from datetime import datetime,timedelta,timezone; print((datetime.now(timezone.utc)+timedelta(minutes=20)).isoformat())')"
export SKYNET_ANALYSIS_SOURCE=routerai SKYNET_KIMI_RUN_ID="${SKYNET_KIMI_RUN_ID:-public-demo}"
.venv/bin/python - <<'PY'
import os
from server.paid import RouterAIClient

client = RouterAIClient.from_env()
tariff = client.verified_tariff()
input_upper = min(tariff.max_input, tariff.max_context)
client.budget.protect(os.environ['SKYNET_KIMI_RUN_ID'], {'demo': (1, tariff.upper_cost(input_upper, 1024))})
PY
SKYNET_DB=.local/paid-demo.sqlite3 SKYNET_DEMO_AUTH=1 SKYNET_CORS_ORIGINS=http://127.0.0.1:4173 \
  .venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

При запущенном сервере отправьте один визит из учебной смены из другого терминала.

```sh
.venv/bin/python -c 'import json; from pathlib import Path; print(json.dumps(json.loads(Path("web/examples/mobile-office-shift.json").read_text())["visits"][0]))' \
  | curl -fsS -H 'Authorization: Bearer demo-seller-token' -H 'Content-Type: application/json' \
      --data-binary @- http://127.0.0.1:8000/visits
```

Когда визит станет `ready`, его разбор доступен в «Моих визитах» продавца или через `GET /visits/{visit_id}/analysis`. Источник `routerai` означает, что совет модели прошёл проверку по исходным репликам. Если совет модели не прошёл проверку, сервер сохраняет локальный разбор. Для возврата к локальной обработке запустите сервер с `RUN_APPROVED=0`.

## Тарифы и проверки

Смена содержит 72 учебных диалога Gemini и 598 реплик по опубликованным условиям «Кантри» и «Кантри Pro». Исходы заданы в сценариях: 50 заявок, 11 отказов и 11 отложенных решений. Прайс просмотрен 29 ноября 2026 года. Каталог фиксирует ссылки, сроки оплаты, отдельную стоимость подключения и условия Выборгского района. Клиенты, сотрудники, адреса, покрытие и исходы консультаций вымышлены. Условия по конкретному адресу требуют подтверждения. [Снимок каталога](server/catalog/skynet-private-house-2026-11-29.json) · [Тарифы для частного дома](https://skynet.ru/internet-v-chastnyj-dom/)

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
RUN_APPROVED=0 .venv/bin/python -m pytest -q
node --test web/client.test.mjs web/case-demo.test.mjs web/visit-questions.test.mjs
```

Браузерные тесты и проверка локального API описаны в [инструкции фронтенда](web/README.md).
