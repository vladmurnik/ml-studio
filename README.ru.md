# ML Studio

[English](README.md) | **Русский**

Визуальный конструктор ML-пайплайнов: SQL-источники → преобразования → модели scikit-learn → метрики → автономный Python-скрипт.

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

## Настройки

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `MLSTUDIO_DATA_DIR` | `./data` | SQLite, кэш, checkpoint, модели, запуски |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | Адрес и порт сервера |
| `MLSTUDIO_AUTH_REQUIRED` | `1` | `1` включает вход и CSRF; `0` — открытый локальный режим |
| `MLSTUDIO_BOOTSTRAP_TOKEN` | — | Явный токен первого запуска вместо файла |
| `MLSTUDIO_SESSION_HOURS` | `12` | Время жизни сеанса |
| `MLSTUDIO_COOKIE_SECURE` | — | `1` включает `Secure` cookie за HTTPS |
| `MLSTUDIO_CORS_ORIGINS` | локальные | Разрешённые origin через запятую |
| `MLSTUDIO_TRUST_PROXY` | — | `1` доверяет `X-Forwarded-For`/`X-Real-IP` за прокси |

## Безопасность

- Пароли хранятся как `scrypt` с солью; сессия — случайный токен в `HttpOnly; SameSite=Strict` cookie, в БД только SHA-256.
- Изменяющие запросы из UI требуют `X-CSRF-Token`; скрипты используют сессию или личный API-токен через `Authorization: Bearer`.
- Личные API-токены (`mlst_...`) показываются один раз, хранятся как SHA-256, имеют срок и отзыв; управлять сессиями, паролем и другими токенами через них нельзя.
- Лимиты попыток входа, CSP и защитные заголовки, журнал аудита с фильтрами и экспортом CSV.
- В модалке «Аккаунт»: активные сеансы, завершение сеансов, смена пароля. Смена пароля или отключение пользователя отзывают сессии и API-токены.
- Роли: глобальные `admin`/`member`; в команде `owner`/`editor`/`viewer`. Проекты, подключения, модели и внешние машины привязаны к команде.
- У проектов есть оптимистическая версия (`?version=N`, `409` при конфликте) и блокировка редактирования на 120 с.
- Внешние машины используют только SSH-ключи/агент, `BatchMode=yes`, строгий `known_hosts`; произвольные shell-команды из UI недоступны.

## Возможности

- **Проекты**: создание, переименование, дублирование, поиск, фильтр по команде, удаление, перенос между командами с переносом неиспользуемых подключений/моделей, экспорт/импорт JSON (`mlstudio.project` v1), экспорт в автономный Python-скрипт.
- **Редактор**: SQL-источники → преобразования → обучение/оценка/применение; черновики исключены из проверок, запусков и экспорта; выбор строк/колонок на связях; кэш по fingerprint; checkpoint; предпросмотр с профилем колонок и выгрузкой CSV.
- **Запуски**: весь граф или до выбранного узла, отмена, перечитывание источников, история, сравнение метрик, скачивание скрипта запуска и лога worker.
- **Модели**: 32 регрессора/классификатора sklearn, ансамбли stacking/voting, дообучение (`partial_fit`, `warm_start`, `refit`), важность признаков, библиотека моделей, REST-предсказания и пакетный инференс CSV/JSONL.
- **Совместная работа**: команды и роли, комментарии, лента активности проекта, аудит, четыре темы UI (тёмная, светлая, тёплая, холодная).
- **Подключения**: SQLite, DuckDB, PostgreSQL/Redshift, MySQL/MariaDB, SQL Server, Oracle, ClickHouse, Snowflake. Пароль БД задаётся именем переменной окружения `MLSTUDIO_*` и не хранится.

### Блоки

- **Источники**: SQL-запрос, сохранённая модель.
- **Подготовка**: фильтр, вычисляемая колонка, удаление/заполнение пропусков, кодирование категорий, переименование колонок.
- **Объединение/выборка**: join, группировка и агрегация, union, выборка, сортировка.
- **ML**: train/test split, обучение, ансамбль, дообучение, оценка, применение.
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

## Выполнение и хранение

- Каждый блок компилируется в Python; таблицы — Parquet, модели — joblib + `.meta.json`, метрики — `.metrics.json`.
- Запуски идут в отдельном процессе (`python -m mlstudio.worker <run_id>`), API опрашивает статус.
- Метаданные: `data/app.db`. Файлы: `data/cache/`, `data/checkpoints/`, `data/artifacts/models/`, `data/runs/<id>/`.
- Экспортированные скрипты используют DuckDB, pandas, scikit-learn и SQLAlchemy. Файлы SQLite/DuckDB и модели встраиваются. Для серверных БД нужен драйвер и доступ к серверу.

## Тесты

```sh
uv run pytest -q
cd frontend && npx tsc --noEmit && npm run build
```

## Ограничения

- Признаки моделей должны быть числовыми/логическими; категории кодируйте заранее. Коды категорий зависят от обучающих данных.
- Нет CV/подбора гиперпараметров, расписаний, мониторинга дрейфа и встроенного TLS.
- Только Linux (`run.sh`).
