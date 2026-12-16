# CI Agent

Агент для поиска и исправления ошибок GitHub Actions. Получает задания из PostgreSQL,
подготавливает код нужного коммита и логи CI, затем работает с кодом через LLM и инструменты.

В Docker Compose запускаются агент, Flask-сервер для вебхуков, PostgreSQL и nginx.
Сервер ставит в очередь упавшие запуски CI. Воркер проверяет актуальность коммита
и сохраняет итог сессии в PostgreSQL. Для доверенного проекта с unittest можно
[включить публикацию исправлений в отдельную ветку](DOCKER.md#автопубликация).

## CI

При пуше в `main` и в pull request в эту ветку [GitHub Actions](https://github.com/hahah-eto-ya-maga/ci-agent/actions)
проверяет код через Ruff, запускает тесты агента, сервера и CLI, проверяет
миграции и очередь на PostgreSQL 17 и собирает оба Docker-образа.
Запустить проверки вручную можно через **Actions → CI → Run workflow**.

## Запуск

Нужны Docker и Docker Compose.

```bash
cp .env.example .env
```

Заполни `.env` перед первым запуском.

- `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `MODEL_ID` — ключ, адрес API и модель с поддержкой вызова инструментов.
- `GITHUB_TOKEN` — токен аккаунта бота с доступом к репозиторию и логам Actions.
- `GITHUB_WEBHOOK_SECRET` — общий секрет с настройкой webhook в GitHub.
- `POSTGRES_PASSWORD` — пароль базы данных.
- `CI_AGENT_TOKEN` — отдельный случайный токен для доступа CLI к истории задач.

```bash
docker compose up --build -d
```

Проверь сервер на [localhost:8080/health](http://localhost:8080/health).
Для доставки вебхуков на `POST /webhook` GitHub нужен публичный HTTPS-адрес.

```bash
docker compose logs -f agent  # логи агента
docker compose down           # остановка
```

Данные и журналы сохраняются в Docker volumes. Подробнее — [DOCKER.md](DOCKER.md).

## Установка CLI

Нужен Python 3.10+. Выполни из корня репозитория на ноутбуке.

```bash
python -m pip install --user pipx
python -m pipx ensurepath
python -m pipx install --editable ./cli
```

Открой новый терминал. Команда `ci-agent` запускает интерактивный режим.
Чтобы посмотреть запись тестовой задачи №2 с падением CI, правкой и повторным
запуском теста, выполни `ci-agent demo` или введи `/demo` внутри клиента.
Запись входит в пакет и работает без сервера. Для пошагового просмотра есть
`ci-agent demo --watch`.

Для доступа к задачам локального сервера сохрани значение `CI_AGENT_TOKEN`
из `.env` одной строкой в `~/.ci-agent/token` или задай одноимённую переменную
окружения. В новой базе список задач пуст. Подставь ID из `ci-agent tasks`.

```bash
ci-agent status
ci-agent tasks
ci-agent watch 42
ci-agent logs 42 --verbose
```

[Настройки CLI](cli/README.md) · [Миграции для существующей базы](db/README.md)
