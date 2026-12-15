# CI Agent CLI

Из корня репозитория установи клиент для Python 3.10+ в отдельное окружение.

```sh
python -m pip install --user pipx
python -m pipx install --editable ./cli
python -m pipx ensurepath
```

Открой новый терминал и запусти из любой папки.

```sh
ci-agent
ci-agent status
ci-agent --url http://localhost:8080 status
ci-agent --help
ci-agent --version
```

В интерактивном режиме доступны `/status`, `/help` и `/exit`.
По умолчанию клиент обращается к `http://localhost:8080`. Для другого адреса
задай переменную `CI_AGENT_URL` или передай `--url` перед командой.

`status` проверяет только HTTP-ответ `/health`. При ошибке команда возвращает код 1.
Состояние PostgreSQL и воркера этот маршрут пока не проверяет.

В режиме editable изменения Python-файлов видны при следующем запуске.
Если переместить репозиторий, потребуется переустановить клиент по новому пути.
