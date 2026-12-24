"""Запрос разрешения администратора перед отправкой расформирования."""
import hashlib
import json

from ..payments import transport
from . import reaggregation
from .models import CodeInfo, Contour

PATH = "/api/marking/disband"
WAITING = "Заявка ждёт подтверждения в админке. После одобрения повторите действие с теми же наборами."


def authorize(sets: list[CodeInfo], inn: str, contour: Contour) -> bool:
    snapshot = sorted((info.code, info.product_group, sorted(info.children)) for info in sets)
    body = {
        "inn": inn,
        "contour": contour.value,
        "codes": [code for code, _, _ in snapshot],
        "composition": hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest(),
    }
    try:
        request = transport.post(PATH, body)
        if request["state"] != "approved":
            return False
        confirmation = transport.post(f"{PATH}/{int(request['id'])}/use", body)
    except transport.ServerError as error:
        if error.status == 404:
            raise ValueError("Для подтверждения заявок обновите сервер RetailCore.") from error
        raise
    if confirmation["state"] != "used" or confirmation["id"] != request["id"]:
        raise ValueError("Сервер не подтвердил разрешение на расформирование.")
    return True


def send_many(sets, inn, thumbprint, contour, *, progress=None):
    if authorize(sets, inn, contour):
        return reaggregation.disband_many(sets, inn, thumbprint, contour, progress=progress)
    return None


def send_one(package, codes, info, inn, thumbprint, contour):
    if authorize([info], inn, contour):
        return reaggregation.disband(package, codes, info, inn, thumbprint, contour)
    return None
