# Архитектура CI Agent

В [Docker Compose](docker-compose.yml) есть два фоновых процесса. Воркер
исправляет код. Поллер ищет сбои в GitHub Actions и отслеживает проверки
опубликованных исправлений. Они обмениваются состоянием через PostgreSQL.

## Карта процессов

| Сервис | Точка входа | Задача |
|---|---|---|
| `nginx` | [default.conf](nginx/default.conf) | Принимает HTTP-запросы и передаёт их серверу |
| `server` | [server/app.py](server/app.py) | Проверяет подпись вебхука, ставит задачи в очередь и отдаёт историю через HTTP и SSE |
| `postgres` | [db/](db/README.md) | Хранит задачи, статусы и события |
| `agent` | [agent/main.py](agent/main.py) | Запускает рабочий цикл из [worker.py](agent/worker.py) |
| `actions-poller` | [agent/poll_actions.py](agent/poll_actions.py) | Опрашивает GitHub каждые 30 секунд при включённом профиле `poll` |

[CLI](cli/README.md) запускается отдельно и обращается к API через nginx.
Команда `watch` получает новые события по SSE. Остановка клиента не прерывает задачу.

### Почему у воркера и поллера один Dockerfile

Оба процесса используют GitHub-клиент, типы задач и доступ к PostgreSQL
из каталога `agent/`. Compose собирает для них два именованных образа по
[общему Dockerfile](agent/Dockerfile). У каждого контейнера своя команда запуска,
своё окружение и собственный пул подключений к БД.

| | Воркер | Поллер |
|---|---|---|
| Команда | `python agent/main.py` | `python agent/poll_actions.py` |
| Источник работы | Задачи `queued` | GitHub Actions и задачи `waiting_ci` |
| Доступ к модели | Да | Нет |
| Том рабочих папок | Да | Нет |

Настройки разделены между `WorkerConfig` и `PollerConfig` в
[config.py](agent/config.py). Параметры подключения `PG*` читает драйвер PostgreSQL.

## Путь задачи

```mermaid
flowchart TD
    GH[GitHub Actions] -->|workflow_run| N[nginx]
    P[actions-poller] -->|Поиск запусков| GH
    P -->|Подписанный POST /webhook| N
    N --> S[server]
    S -->|queued| DB[(PostgreSQL)]
    DB -->|Захват задачи| W[agent]
    W -->|Статус и события| DB
    W -->|Push исправления| GH
    DB -->|waiting_ci| P
    P -->|Результат CI и PR| DB
    CLI -->|История и SSE| N
```

1. **Доставка.** GitHub отправляет вебхук напрямую или поллер находит сбой
   и формирует подписанный запрос внутри сети Compose. Повторная доставка
   одной попытки запуска не создаёт дубликат.
2. **Захват.** Воркер забирает старейшую доступную задачу и переводит её в
   `running`. Одновременно на одной ветке репозитория работает один воркер.
3. **Подготовка.** [Загрузчик](agent/workspace/loader.py) создаёт рабочую папку
   для точного SHA из Git-кеша и сохраняет логи нужной попытки в `ci.log`.
4. **Исправление.** [AgentSession](agent/core/session.py) запрашивает модель,
   вызывает инструменты и возвращает их результаты модели. До каждой записи
   [хук PreToolUse](agent/core/hooks/permissions.py) проверяет путь. Для оболочки
   [LocalBackend](agent/workspace/backends/local.py) ограничивает запись через Linux Landlock.
   При включённом Executor команды выполняются в контейнере конкретной задачи.
5. **Публикация.** Без автопубликации сессия завершается статусом `completed`.
   Воркер получает разрешение на push из `repositories` при выдаче задачи.
   При включённой публикации [publisher.py](agent/workspace/publisher.py) проверяет
   изменения по тем же [правилам путей](agent/core/paths.py) и повторяет команду
   последнего успешного `run_tests` на отдельной копии снимка. Любая новая правка
   или неудачный вызов `run_tests` сбрасывает предыдущий результат. Перед push
   воркер сверяет SHA исходной ветки. После push он записывает `waiting_ci`
   и может взять следующее задание.
6. **Повторный CI.** Поллер ищет тот же workflow по ветке и SHA исправления,
   затем проверяет найденный запуск по ID. Неуспешный запуск даёт `failed`.
   При успехе поллер может оформить черновик PR и завершает задачу со статусом
   `succeeded`. Подробности PR сохраняются отдельным событием.

Даже при прямой доставке вебхуков для завершения `waiting_ci` требуется поллер.
Исходный workflow должен запускаться на push в ветки `ci-agent/*`.
Условия и параметры описаны в [инструкции по публикации](DOCKER.md#автопубликация).

## Рабочая среда агента

Воркер создаёт один [Workspace](agent/workspace/workspace.py) на задачу
и передаёт его в `AgentSession`. Инструменты используют методы этой среды.
[LocalBackend](agent/workspace/backends/local.py) работает с подготовленной
Git-копией на диске воркера. В Docker она находится в томе `agent_repos`.

```text
edit_file → Workspace.read_text  → CheckoutFiles.read_bytes
          → Workspace.write_text → проверка пути → CheckoutFiles.write_bytes
bash, run_tests → Workspace.run → LocalBackend.run  → setpriv → /bin/sh
                                → DockerBackend.run → Executor → Docker exec
```

| Операция сессии | Метод рабочей среды |
|---|---|
| Проверка разрешения перед записью | `check_write` |
| Чтение и запись текста | `read_text`, `write_text` |
| Поиск файлов | `glob` |
| Запуск команды | `run` возвращает код завершения, stdout и stderr |

Инструменты отвечают за формат ответа модели, ограничение вывода и замену
текста при редактировании. `Workspace` отвечает за UTF-8 и правила
`PROTECTED_PATHS`. Перед записью он запрашивает у бэкенда путь относительно
корня и проверяет его по общим правилам. [CheckoutFiles](agent/workspace/backends/files.py) проверяет границы
каталога и ссылки. Проверка записи работает и при прямом вызове `write_text`.

[Контракты бэкендов](agent/workspace/backends/base.py) разделены по возможностям.
`WorkspaceBackend` задаёт рабочий каталог и освобождение ресурсов,
`SupportsFilesystem` — файловые операции, `SupportsCommands` — запуск команд.
При отсутствии нужной возможности инструмент возвращает ошибку.
Файловые операции через командную оболочку не подменяются.

### Контейнеры задач

При `EXECUTOR_ENABLED=1` [DockerBackend](agent/workspace/backends/docker.py)
отправляет относительный путь в томе через `POST /workspaces`. Внутренний
[HTTP API](executor/app.py) требует токен. Оба процесса читают его из файла
`/run/secrets/executor_token`, подключённого через Compose Secrets.
[ContainerManager](executor/container_manager.py)
проверяет формат пути, задаёт образ, монтирует только подкаталог задачи
и возвращает случайный ID. Клиенту недоступны произвольные параметры Docker.

Все вызовы `POST /workspaces/<id>/exec` одной сессии используют общий контейнер
и отдельные процессы оболочки. Выйдя из `with Workspace(...)`, воркер вызывает
`DELETE /workspaces/<id>`. Перед публикацией та же фабрика создаёт отдельную
среду для снимка Git. Только Executor получает Docker-сокет. Контейнеры задач
не подключены к сети Compose и не получают секреты воркера.

При выходе из `with` воркер закрывает среду даже при ошибке сессии.
Рабочая копия остаётся на диске. Загрузка кода и публикация через Git
выполняются на стороне воркера. Для будущей удалённой среды потребуется
передать ей подготовленный код и вернуть правки до публикации.

## Где менять поведение

| Изменение | Модуль |
|---|---|
| Фильтрация исходных запусков и расписание опроса | [poll_actions.py](agent/poll_actions.py) |
| Запросы к GitHub API, авторизация Git, fetch и push | [github/client.py](agent/github/client.py) |
| Условия открытия PR, его текст и лимит повторных попыток | [github/pull_request.py](agent/github/pull_request.py) |
| Проверки актуальности задачи и порядок обработки | [worker.py](agent/worker.py) |
| Типы задач и результата PR | [models/task.py](agent/models/task.py) |
| SQL воркера и поллера | [storage/database.py](agent/storage/database.py) |
| Постановка в очередь и чтение истории сервером | [server/database.py](server/database.py) |
| Запись событий и журналы воркера | [storage/events.py](agent/storage/events.py), [storage/task_logging.py](agent/storage/task_logging.py) |
| Вывод событий в терминале | [cli/src/ci_agent/history.py](cli/src/ci_agent/history.py) |

При ошибке оформления PR поллер оставляет задачу в `waiting_ci` для следующей
попытки. Число ошибок берётся из событий текущей попытки воркера и сохраняется
при перезапуске процесса. После третьей ошибки поллер завершает задачу
с результатом CI. Перед повторным созданием PR проверяется наличие уже
существующего запроса, включая закрытые.
