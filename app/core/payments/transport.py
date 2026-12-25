"""Связь с сервером оплат: адрес, токен, запросы, ошибки.

Модуль не зависит от Qt: запрос уходит из фоновой задачи, а разбирать ответ и
показывать ошибку должен уметь и pytest без запущенного интерфейса.

Используется `urllib` из стандартной библиотеки, а не `requests`: приложение
собирается в один exe, и каждая новая зависимость — это лишние мегабайты и ещё
одна библиотека, которую придётся обновлять при находке уязвимости. Запросов
здесь десяток видов, ради них тянуть внешний клиент незачем.

Токен живёт в памяти процесса и на диск не пишется. Пароль тем более: при
следующем запуске приложение спросит его заново.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import socket
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ... import __version__
from .. import net
from .safe_files import safe_name

TIMEOUT = 120
VERSION_TIMEOUT = 5
_SEMVER_RE = re.compile(r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})(?:-[0-9A-Za-z.-]{1,32})?$")


def _valid_semver(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 48:
        return ""
    return cleaned if _SEMVER_RE.fullmatch(cleaned) else ""


def fetch_api_version(base_url: str) -> str:
    """Запрашивает публичную версию API без изменения текущей сессии."""
    cleaned_base = (base_url or "").strip().rstrip("/")
    if not cleaned_base:
        return ""
    parsed = urllib.parse.urlparse(cleaned_base)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        **CLIENT_HEADERS,
    }
    request = urllib.request.Request(
        f"{cleaned_base}/api/version",
        headers=headers,
        method="GET",
    )
    try:
        with urllib.request.urlopen(
            request,
            timeout=VERSION_TIMEOUT,
            context=net.context,
        ) as response:
            if getattr(response, "status", 200) != 200:
                return ""
            body = _response_body(response)
            if not body or len(body) > 4096:
                return ""
            payload = json.loads(body)
    except (
        urllib.error.HTTPError,
        urllib.error.URLError,
        socket.timeout,
        ssl.SSLError,
        OSError,
        EOFError,
        ValueError,
    ):
        return ""
    if not isinstance(payload, dict):
        return ""
    return _valid_semver(payload.get("version"))


def _platform() -> str:
    return ("windows" if sys.platform.startswith("win")
            else "macos" if sys.platform == "darwin" else "linux")


# Кто обращается: версия и система. Сервер запоминает их у учётки, и администратор
# видит, кто уже обновился. Ничего другого о компьютере не отправляется.
CLIENT_HEADERS = {"X-App-Version": __version__, "X-App-Platform": _platform()}
# Сервер отдаёт всю историю одним ответом — несколько мегабайт JSON. На
# офисном канале это секунды, поэтому таймаут заметно больше обычного.


class ServerError(Exception):
    """Сервер ответил, но отказал. Текст пригоден для показа пользователю."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class AuthError(ServerError):
    """Нужен вход: токена нет, он истёк или учётку отключили."""


class OfflineError(ServerError):
    """До сервера не достучались. Данные не изменились — можно повторить."""


class PaymentsMaintenance(ServerError):
    """Администратор временно приостановил общую базу оплат."""


@dataclass
class Session:
    """Кто вошёл и чем подписаны запросы."""

    base_url: str = ""
    token: str = ""
    login: str = ""
    # Идентификатор учётной записи. Закрепление поставщиков хранится по нему, а
    # не по имени: в выгрузке 1С один человек записан десятком написаний.
    user_id: int = 0
    full_name: str = ""
    is_admin: bool = False
    responsible: tuple[str, ...] = ()
    # Направления вошедшего: Beauty, Fashion. По ним вкладка поставщиков
    # ставит первый отбор — это умолчание, а не ограничение доступа.
    directions: tuple[str, ...] = ()
    # Разделы, закрытые администратором (коды из app/ui/pages.py). Список
    # закрытых, а не открытых: новый раздел должен появляться у всех сам.
    denied_pages: tuple[str, ...] = ()
    expires_at: datetime | None = None
    # Пароль выдан администратором: работать можно, но приложение потребует
    # заменить его прежде, чем показать данные.
    must_change_password: bool = False

    @property
    def active(self) -> bool:
        return bool(self.token and self.base_url)

    @property
    def expiring(self) -> bool:
        """Пора продлевать: до конца срока меньше часа."""
        if not self.expires_at:
            return False
        return datetime.now() >= self.expires_at - timedelta(hours=1)

    def may_edit(self, responsible: str) -> bool:
        return self.is_admin or responsible in self.responsible

    def may_open(self, code: str) -> bool:
        """Показывать ли раздел. Незнакомый код — да: права хранят закрытые."""
        return code not in self.denied_pages

    def clear(self) -> None:
        self.token = ""
        self.login = ""
        self.user_id = 0
        self.full_name = ""
        self.is_admin = False
        self.responsible = ()
        self.directions = ()
        self.denied_pages = ()
        self.expires_at = None
        self.must_change_password = False


# Одна сессия на процесс: окно оплат, фоновые задачи и диалоги смотрят на неё же.
session = Session()


def _url(path: str, params: dict[str, Any] | None = None) -> str:
    url = session.base_url.rstrip("/") + path
    if not params:
        return url
    pairs: list[tuple[str, str]] = []
    for name, value in params.items():
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, (list, tuple)):
            pairs.extend((name, str(item)) for item in value)
        elif isinstance(value, bool):
            pairs.append((name, "true" if value else "false"))
        else:
            pairs.append((name, str(value)))
    return f"{url}?{urllib.parse.urlencode(pairs)}" if pairs else url


def _send(request: urllib.request.Request) -> Any:
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=net.context) as response:
            body = _response_body(response)
            return json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        raise _failure(error, authorization=request.get_header("Authorization")) from None
    except (urllib.error.URLError, socket.timeout, ssl.SSLError, OSError, EOFError) as error:
        raise OfflineError(
            "Сервер оплат недоступен. Проверьте подключение к сети."
            f"\n\nПодробности: {error}") from None


def _response_body(response: Any) -> bytes:
    body = response.read()
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    return gzip.decompress(body) if body and encoding == "gzip" else body


def _failure(error: urllib.error.HTTPError, *, authorization: str | None = None) -> ServerError:
    """Ответ об ошибке → исключение с человеческим текстом."""
    try:
        detail = json.loads(_response_body(error)).get("detail", "")
    except (ValueError, AttributeError, OSError, EOFError):
        detail = ""
    if isinstance(detail, dict):
        message = str(detail.get("message") or "")
        if error.code == 503 and detail.get("code") == "payments_maintenance":
            return PaymentsMaintenance(message or "В разделе «Оплаты» идут техработы.", 503)
        detail = message
    if isinstance(detail, list):
        # Ошибка проверки полей от FastAPI приходит списком.
        detail = "; ".join(str(item.get("msg", item)) for item in detail)
    if error.code in (401, 403) and not detail:
        detail = "Недостаточно прав"
    if error.code == 401:
        # Запоздалый ответ старой задачи не должен завершать новый вход.
        if authorization is None or authorization == f"Bearer {session.token}":
            session.clear()
        return AuthError(detail or "Требуется вход", 401)
    return ServerError(detail or f"Сервер ответил кодом {error.code}", error.code)


def _request(method: str, path: str, *, params: dict | None = None,
             body: Any = None, authorized: bool = True) -> Any:
    data, headers = None, {"Accept": "application/json", "Accept-Encoding": "gzip",
                           **CLIENT_HEADERS}
    if body is not None:
        data = json.dumps(body, default=_encode).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if authorized:
        if not session.active:
            raise AuthError("Вход в систему не выполнен")
        headers["Authorization"] = f"Bearer {session.token}"
    request = urllib.request.Request(_url(path, params), data=data,
                                     headers=headers, method=method)
    return _send(request)


def _encode(value: Any) -> str:
    """Даты и время в JSON — строкой ISO, как их ждёт сервер."""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    raise TypeError(f"{type(value).__name__} не сериализуется")


def get(path: str, params: dict | None = None) -> Any:
    return _request("GET", path, params=params)


def post(path: str, body: Any = None, params: dict | None = None) -> Any:
    return _request("POST", path, body=body, params=params)


def patch(path: str, body: Any = None) -> Any:
    return _request("PATCH", path, body=body)


def put(path: str, body: Any = None) -> Any:
    return _request("PUT", path, body=body)


def delete(path: str) -> Any:
    return _request("DELETE", path)


# --- файлы ---------------------------------------------------------------------

def upload(path: str, source: str) -> Any:
    """Отправляет файл на сервер как multipart/form-data.

    Тело собирается вручную: в стандартной библиотеке готового кодировщика
    multipart нет, а тянуть ради одной загрузки внешний клиент незачем. Файл
    читается целиком — вложения ограничены сервером двадцатью пятью мегабайтами.
    """
    if not session.active:
        raise AuthError("Вход в систему не выполнен")
    boundary = "----RetailCore" + uuid.uuid4().hex
    # Имя идёт в заголовок: кавычка или перевод строки в нём ломали бы запрос.
    name = safe_name(os.path.basename(source), "file")
    with open(source, "rb") as handle:
        content = handle.read()

    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")

    request = urllib.request.Request(
        _url(path), data=head + content + tail,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {session.token}",
            "Accept": "application/json",
            **CLIENT_HEADERS,
        }, method="POST")
    return _send(request)


def download(path: str, target: str) -> str:
    """Скачивает вложение в указанный файл."""
    if not session.active:
        raise AuthError("Вход в систему не выполнен")
    request = urllib.request.Request(
        _url(path), headers={"Authorization": f"Bearer {session.token}", **CLIENT_HEADERS})
    partial = target + ".part"
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT, context=net.context) as response:
            with open(partial, "wb") as handle:
                while chunk := response.read(1024 * 256):
                    handle.write(chunk)
    except urllib.error.HTTPError as error:
        _drop(partial)
        raise _failure(error, authorization=request.get_header("Authorization")) from None
    except (urllib.error.URLError, socket.timeout, ssl.SSLError, OSError) as error:
        _drop(partial)
        raise OfflineError(f"Не удалось скачать вложение: {error}") from None
    # Переименование последним шагом: оборванная закачка не должна остаться
    # под именем целого файла и открыться потом как испорченный документ.
    os.replace(partial, target)
    return target


def _drop(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


# --- вход ----------------------------------------------------------------------

def sign_in(base_url: str, login: str, password: str) -> Session:
    """Вход по логину и паролю. Заполняет общую сессию процесса."""
    session.base_url = base_url.rstrip("/")
    body = urllib.parse.urlencode({"username": login, "password": password})
    request = urllib.request.Request(
        _url("/api/auth/token"), data=body.encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST")
    answer = _send(request)
    _adopt(answer)
    return session


def refresh() -> Session:
    """Продлевает токен, пока старый ещё действует."""
    _adopt(post("/api/auth/refresh"))
    return session


def restore(saved: object) -> Session:
    """Поднимает сессию из сохранённого токена, не спрашивая пароль.

    Сервер здесь не опрашивается: проверка отложена до первого запроса, а
    он всё равно случится сразу — интерфейс тянет данные при открытии. Ходить
    за подтверждением отдельно значило бы задерживать запуск ради ответа,
    который придёт через секунду сам.
    """
    session.base_url = getattr(saved, "base_url", "")
    session.token = getattr(saved, "token", "")
    session.login = getattr(saved, "login", "")
    session.user_id = int(getattr(saved, "user_id", 0) or 0)
    session.full_name = getattr(saved, "full_name", "")
    session.is_admin = bool(getattr(saved, "is_admin", False))
    session.responsible = tuple(getattr(saved, "responsible", ()))
    session.directions = tuple(getattr(saved, "directions", ()))
    session.denied_pages = tuple(getattr(saved, "denied_pages", ()))
    session.expires_at = getattr(saved, "expires_at", None)
    # Требование сменить пароль снимается только заменой и переживает
    # перезапуск на сервере: восстановленная сессия о нём не помнит, а первый
    # же вход по паролю его вернёт.
    session.must_change_password = False
    return session


def _adopt(answer: dict) -> None:
    session.token = answer["access_token"]
    session.login = answer["login"]
    # Сервер прежней версии идентификатор не присылает: закрепление поставщиков
    # там ещё не заведено, и отбор «мои» просто не предлагается.
    session.user_id = int(answer.get("user_id", 0))
    session.full_name = answer["full_name"]
    session.is_admin = bool(answer["is_admin"])
    session.responsible = tuple(answer.get("responsible", ()))
    session.directions = tuple(answer.get("directions", ()))
    # Сервер прежней версии о правах на разделы не знает — тогда открыты все.
    session.denied_pages = tuple(answer.get("denied_pages", ()))
    session.must_change_password = bool(answer.get("must_change_password", False))
    session.expires_at = datetime.now() + timedelta(
        seconds=int(answer.get("expires_in", 0)))


def sign_out() -> None:
    session.clear()


def change_password(old_password: str, new_password: str) -> None:
    answer = post("/api/auth/password",
                  {"old_password": old_password, "new_password": new_password})
    # Сервер новой версии выдаёт после смены пароля новый вход взамен
    # нынешнего. Сервер прежней версии отвечает пустым телом — тогда менять
    # нечего.
    if isinstance(answer, dict) and answer.get("access_token"):
        _adopt(answer)
        # Сохранённый рядом токен устарел бы, и первый же запуск потребовал бы
        # пароль заново.
        from . import session_store

        session_store.save(session)
