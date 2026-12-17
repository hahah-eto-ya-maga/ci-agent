import httpx
from rich.table import Table
from rich.text import Text

from ci_agent.client import ClientError, api, check_response, get_json


USAGE = ("repos [add OWNER/REPO [LOGIN] | enable/disable/remove OWNER/REPO | "
         "configure OWNER/REPO [actor=LOGIN] [publish=on/off] [pr=on/off]]")
STATUS = {"enabled": "Подключён", "disabled": "Отключён", "removed": "Удалён из CI Agent"}


def settings(args):
    fields = {"actor": "actor", "publish": "auto_publish", "pr": "create_draft_pr"}
    result = {}
    for arg in args:
        key, _, value = arg.partition("=")
        field = fields.get(key)
        if not field or field in result or not value:
            raise ClientError(USAGE)
        if field == "actor":
            result[field] = value
        elif value in ("on", "off"):
            result[field] = value == "on"
        else:
            raise ClientError(USAGE)
    return result


def repositories(console, url, args):
    action = args[0] if args else "list"
    if not (action == "list" and len(args) <= 1
            or action == "configure" and len(args) >= 3
            or action == "add" and len(args) in (2, 3)
            or action in ("enable", "disable", "remove") and len(args) == 2):
        raise ClientError(USAGE)
    try:
        with api(url, admin=action != "list") as client:
            if action == "list":
                rows = get_json(client, "api/repos")["repos"]
                if not rows:
                    console.print("Нет подключённых репозиториев.")
                    return
                table = Table("Репозиторий", "Автор", "Статус", "Push", "Draft PR",
                              padding=(0, 0) if console.width < 94 else (0, 1))
                for row in rows:
                    table.add_row(Text(row["name"], overflow="fold"), Text(row["actor"], overflow="fold"), STATUS[row["status"]],
                                  "да" if row["auto_publish"] else "нет",
                                  "да" if row["create_draft_pr"] else "нет")
                console.print(table)
                return
            body = {"name": args[1]}
            if action == "configure":
                body.update(settings(args[2:]))
            elif len(args) == 3:
                body["actor"] = args[2]
            response = client.post(f"api/repos/{action}", json=body)
            if response.status_code == 409:
                if response.json()["error"] == "busy":
                    raise ClientError("Дождитесь завершения активных задач и повторного CI.")
                raise ClientError("Репозиторий уже добавлен. Для включения используйте repos enable.")
            if response.status_code == 400:
                if response.json().get("error") == "publish_required":
                    raise ClientError("Для Draft PR включите публикацию через publish=on.")
                raise ClientError("Проверьте имя OWNER/REPO и логин GitHub.")
            if response.status_code in (401, 503):
                raise ClientError("Проверьте CI_AGENT_ADMIN_TOKEN и доступность API.")
            if response.status_code == 404:
                raise ClientError("Репозиторий не найден в CI Agent.")
            check_response(response)
            row = response.json()
            if action == "configure":
                console.print(Text(f"{row['name']} · Настройки сохранены"))
                return
            console.print(Text(f"{row['name']} · {STATUS[row['status']]}"))
    except (httpx.HTTPError, ValueError, KeyError) as error:
        raise ClientError("Не удалось получить ответ API репозиториев.") from error
