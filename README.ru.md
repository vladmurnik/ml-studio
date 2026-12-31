# ML Studio
[English](README.md) | **Русский**

Визуальный конструктор ML-пайплайнов: SQL- и файловые источники → преобразования → модели scikit-learn → метрики → автономный Python-скрипт.
Бэкенд FastAPI, интерфейс React, метаданные в SQLite, артефакты Parquet/joblib. Работает на Linux.

## Скриншоты

![Страница проектов](docs/screenshots/projects.png)
![Редактор пайплайна](docs/screenshots/editor.png)

## Быстрый старт

Нужны Python 3.11+, [`uv`](https://docs.astral.sh/uv/), Node.js + npm.

```sh
./run.sh
```

Откройте http://127.0.0.1:8000.

`run.sh` создаёт `.venv`, ставит зависимости, собирает фронтенд и запускает один процесс FastAPI (API + статический UI). Доступ по сети:

```sh
HOST=0.0.0.0 PORT=8000 ./run.sh
```

При первом запуске сервер создаёт bootstrap-токен в `data/bootstrap_token` (`0600`) и печатает путь к нему. Введите токен в UI и создайте администратора.

Для доступа по сети поставьте HTTPS-прокси (nginx/Caddy) перед `127.0.0.1:8000`.

Docker:

```sh
docker compose up --build -d
```

Образ собирает фронтенд и запускает API через `uvicorn` на порту `8000`. Compose монтирует `./data` в `/app/data` и проверяет `/api/health`.

Для расписаний и пакетного скоринга запустите планировщик рядом с сервером:

```sh
uv run python -m mlstudio.scheduler
```

## Настройки

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `MLSTUDIO_DATA_DIR` | `./data` | SQLite, кэш, checkpoint, модели, запуски, датасеты |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Адрес и порт сервера |
| `MLSTUDIO_AUTH_REQUIRED` | `1` | `1` включает вход и CSRF; `0` — открытый локальный режим |
| `MLSTUDIO_BOOTSTRAP_TOKEN` | — | Явный токен первого запуска вместо файла |
| `MLSTUDIO_SESSION_HOURS` | `12` | Время жизни сеанса |
| `MLSTUDIO_COOKIE_SECURE` | — | `1` включает `Secure` cookie за HTTPS |
| `MLSTUDIO_CORS_ORIGINS` | локальные | Разрешённые origin через запятую |
| `MLSTUDIO_TRUST_PROXY` | — | `1` доверяет `X-Forwarded-For`/`X-Real-IP` за прокси |
| `MLSTUDIO_INVITE_SIGNUP` | — | `1` разрешает регистрацию новых пользователей по приглашению (по умолчанию выключено) |
| `MLSTUDIO_RUN_TIMEOUT_SECONDS` | `3600` | Максимальная длительность запуска worker |
| `MLSTUDIO_RUN_RETENTION_DAYS` | `30` | Срок хранения завершённых запусков при очистке |
| `MLSTUDIO_CACHE_MAX_GB` | `10` | Лимит кэша при очистке |
| `MLSTUDIO_MAX_LOG_BYTES` | `5000000` | Максимальный размер `worker.log` до ротации |
| `MLSTUDIO_MAX_DATASET_BYTES` | `209715200` | Лимит размера загружаемого датасета (200 МБ) |
| `MLSTUDIO_HOST_RUN_HISTORY_LIMIT` | `100` | Лимит истории удалённых запусков |
| `MLSTUDIO_SCHEDULER_POLL_SECONDS` | `10` | Интервал опроса планировщика |
| `MLSTUDIO_SSH_KNOWN_HOSTS` | — | Свой файл `known_hosts` для внешних машин |

## Безопасность

- Пароли хранятся как `scrypt` с солью; сессия — случайный токен в `HttpOnly; SameSite=Strict` cookie, в БД только SHA-256.
- Изменяющие запросы из UI требуют `X-CSRF-Token`; скрипты используют сессию или личный API-токен через `Authorization: Bearer`.
- Личные API-токены (`mlst_...`) показываются один раз, хранятся как SHA-256, имеют срок и отзыв; управлять сессиями, паролем и другими токенами через них нельзя.
- Лимиты попыток входа, CSP и защитные заголовки, журнал аудита с фильтрами и экспортом CSV. Аудит покрывает отзыв сессий/токенов, отказы в правах, backup/restore/cleanup, внешние машины и remote-run; секреты и токены приглашений не логируются.
- В модалке «Аккаунт»: активные сеансы, завершение сеансов, смена пароля и очистка для админа. Смена пароля или отключение пользователя отзывают сессии и API-токены.
- Роли: глобальные `admin`/`member`; в команде `owner`/`editor`/`viewer`. Проекты, подключения, модели, датасеты и внешние машины привязаны к команде.
- Приглашения в команды одноразовые, по умолчанию действуют 7 дней, хранятся только как SHA-256; принять может существующий пользователь, регистрация нового требует `MLSTUDIO_INVITE_SIGNUP=1`.
- Сервисные токены (`mlsvc_...`) привязаны к команде и опционально к модели, показываются один раз, хранятся как SHA-256 и работают только для предсказаний и пакетного инференса.
- У проектов есть оптимистическая версия (`?version=N`, `409` при конфликте) и блокировка редактирования на 120 с.
- Внешние машины используют только SSH-ключи/агент, `BatchMode=yes`, строгий `known_hosts` с ручным добавлением ключа; произвольные shell-команды из UI недоступны. История удалённых запусков ограничена, имена файлов и каталоги проверяются на path traversal.
- Ошибки API содержат стабильное поле `code` рядом с `detail` для локализации и программной обработки.
- Архивы backup исключают `data/bootstrap_token`, `cache/` и старые логи запусков по умолчанию, защищены от path traversal в tar и переносимы между машинами.

## Возможности

- **Проекты**: создание из шаблонов (пустой, классификация, регрессия, cross-validation, подбор), переименование, дублирование, поиск, фильтр по команде, удаление, перенос между командами с переносом неиспользуемых подключений/моделей, экспорт/импорт JSON (`mlstudio.project` v1), экспорт в автономный Python-скрипт.
- **Редактор**: SQL- и файловые источники → преобразования → обучение/оценка/применение; undo/redo, автосохранение черновика в localStorage с привязкой к версии проекта, индикатор несохранённых изменений, диалог конфликта 409, черновики исключены из проверок, запусков и экспорта; выбор строк/колонок на связях; кэш по fingerprint; checkpoint; предпросмотр с профилем колонок, выгрузкой CSV и сохранением результата узла как датасета.
- **Запуски**: весь граф или до выбранного узла, отмена, перечитывание источников, история, сравнение метрик, таблица/график экспериментов с экспортом CSV, скачивание скрипта запуска и лога worker, таймаут и ротация лога.
- **Модели**: 32 регрессора/классификатора sklearn, ансамбли stacking/voting, cross-validation (`cross_validate`), подбор гиперпараметров grid/random (`tune_model`), дообучение (`partial_fit`, `warm_start`, `refit`), важность признаков, библиотека моделей, версии/стадии (`development`/`staging`/`production`) с линией версий, REST-предсказания и пакетный инференс CSV/JSONL, сервисные токены.
- **Данные**: библиотека датасетов (загрузка CSV/Parquet, предпросмотр, удаление, сохранение результата узла), блок `file_source`, one-hot кодирование, заполнение пропусков по правилам, стратифицированный split, удаление дубликатов, переименование/приведение типов колонок.
- **Расписания**: cron с IANA-часовыми поясами, ручной запуск «Сейчас», история, предупреждение по heartbeat планировщика; пакетный скоринг с результатом в датасет и опциональной записью в SQL-таблицу.
- **Совместная работа**: команды и роли, приглашения, комментарии, лента активности проекта, аудит, интерфейс RU/EN, четыре темы UI (тёмная, светлая, тёплая, холодная), дашборд с последними проектами, запусками и моделями.
- **Подключения**: SQLite, DuckDB, PostgreSQL/Redshift, MySQL/MariaDB, SQL Server, Oracle, ClickHouse, Snowflake. Пароль БД задаётся именем переменной окружения `MLSTUDIO_*` и не хранится.

### Блоки

- **Источники**: SQL-запрос, сохранённая модель, файл-датасет (`file_source`).
- **Подготовка**: фильтр, вычисляемая колонка, удаление/заполнение пропусков (включая правила по колонкам), кодирование категорий, one-hot кодирование, удаление дубликатов, переименование/приведение типов колонок.
- **Объединение/выборка**: join, группировка и агрегация, union, выборка, сортировка.
- **ML**: стратифицированный train/test split, обучение, cross-validation, подбор гиперпараметров, ансамбль, дообучение, оценка, применение.
- **Утилиты**: checkpoint.

### Модели

Регрессия: LinearRegression, Ridge, Lasso, ElasticNet, SGDRegressor, HuberRegressor, BayesianRidge, DecisionTreeRegressor, RandomForestRegressor, ExtraTreesRegressor, GradientBoostingRegressor, HistGradientBoostingRegressor, AdaBoostRegressor, KNeighborsRegressor, SVR, LinearSVR, MLPRegressor.

Классификация: LogisticRegression, SGDClassifier, DecisionTreeClassifier, RandomForestClassifier, ExtraTreesClassifier, GradientBoostingClassifier, HistGradientBoostingClassifier, AdaBoostClassifier, KNeighborsClassifier, SVC, LinearSVC, GaussianNB, MLPClassifier, LDA, QDA.

Метрики: accuracy, precision, recall, F1, ROC-AUC; RMSE, MAE, R².

## API

Документация: `/docs`, `/redoc`, схема `/openapi.json`.

```sh
curl -X POST http://127.0.0.1:8000/api/models/<model_id>/predict \
  -H "Authorization: Bearer mlst_..." \
  -H "Content-Type: application/json" \
  -d '{"records": [{"feature1": 1.5, "feature2": 0.2}]}'
```

## Эксплуатация

```sh
# Резервное копирование и восстановление (SQLite backup API, модели, опционально checkpoints)
uv run python -m mlstudio.backup create --out backups/mlstudio-YYYYMMDD.tar.gz
uv run python -m mlstudio.backup restore backups/mlstudio-YYYYMMDD.tar.gz

# Очистка запусков/кэша/логов (также в админ-модалке и API)
uv run python -m mlstudio.maintenance cleanup --dry-run
uv run python -m mlstudio.maintenance cleanup

# Расписания и пакетный скоринг по расписанию
uv run python -m mlstudio.scheduler
```

## Выполнение и хранение

- Каждый блок компилируется в Python; таблицы — Parquet, модели — joblib + `.meta.json`, метрики — `.metrics.json`.
- Запуски идут в отдельном процессе (`python -m mlstudio.worker <run_id>`), API опрашивает статус. Worker работает в своей process group и убивается при таймауте или отмене.
- Метаданные: `data/app.db` (версии схемы в `schema_migrations`). Файлы: `data/cache/`, `data/checkpoints/`, `data/artifacts/models/`, `data/runs/<id>/`, `data/datasets/`.
- Экспортированные скрипты используют DuckDB, pandas, scikit-learn и SQLAlchemy. Файлы SQLite/DuckDB, модели и файлы датасетов встраиваются. Для серверных БД нужен драйвер и доступ к серверу.

## Тесты

```sh
uv run pytest -q
cd frontend && npx tsc --noEmit && npm run build
```

## Ограничения

- Признаки моделей должны быть числовыми/логическими; категории кодируйте заранее. Коды категорий зависят от обучающих данных.
- Расписания и пакетный скоринг требуют отдельного процесса `mlstudio.scheduler`; API предупреждает, если heartbeat устарел.
- Нет мониторинга дрейфа и встроенного TLS.
- Только Linux (`run.sh`).
