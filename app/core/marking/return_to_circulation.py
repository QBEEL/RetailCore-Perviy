"""Возврат в оборот после вывода для собственных нужд (True API LP_RETURN)."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime

from . import crypto, introduce, service, store, transport
from .models import CodeInfo, CodeState, Contour, Operation, OperationKind, OperationStatus, group_of

REASON = "OWN_USE_RETURN"
REASON_TITLE = "Возврат товара, выведенного для собственных нужд"


def eligible(info: CodeInfo, inn: str) -> bool:
    return (
        info.found and info.valid and bool(info.code and inn and info.product_group)
        and info.owner_inn.strip() == inn and info.state is CodeState.RETIRED
        and info.withdraw_reason in ("USE_OWN", "OWN_USE")
        and info.status_ex in ("", "EMPTY")
    )


def _group(info: CodeInfo) -> str:
    group = group_of(info.product_group)
    return group.code if group else info.product_group.strip().lower()


@dataclass(frozen=True, slots=True)
class Document:
    inn: str
    group: str
    codes: tuple[str, ...]
    reason: str

    title = "Возврат в оборот"
    wire_format = "MANUAL"

    def wire_type(self, product_group: str) -> str:
        if not self.group or product_group.strip().lower() != self.group:
            raise introduce.IntroduceProblem("Неверная товарная группа для возврата.")
        return "LP_RETURN"

    def render(self, extension: str = ".json") -> str:
        if self.reason != REASON:
            raise introduce.IntroduceProblem("Укажите причину возврата в оборот.")
        if not introduce._INN.fullmatch(self.inn):
            raise introduce.IntroduceProblem("Укажите ИНН владельца кодов.")
        if (not self.codes or len(self.codes) > introduce.MAX_PRODUCTS
                or len(self.codes) != len(set(self.codes)) or not all(self.codes)):
            raise introduce.IntroduceProblem("Неверный список кодов для возврата.")
        return json.dumps({
            "trade_participant_inn": self.inn,
            "return_type": self.reason,
            "products_list": [{"ki": code} for code in self.codes],
        }, ensure_ascii=False, indent=2) + "\n"


def _check_session(inn: str, thumbprint: str, contour: Contour) -> None:
    current = service.current()
    if not service.signed_in() or (inn, thumbprint, contour) != (
        current.inn, current.thumbprint, current.contour,
    ):
        raise ValueError("Сеанс «Честного ЗНАКа» сменился. Войдите заново.")


def prepare(codes: tuple[str, ...], inn: str, thumbprint: str,
            contour: Contour) -> tuple[list[Document], int]:
    _check_session(inn, thumbprint, contour)
    groups: dict[str, list[str]] = {}
    circulating = 0
    for info in service.check_exact(tuple(dict.fromkeys(codes)), contour):
        if info.found and info.valid and info.state is CodeState.INTRODUCED:
            circulating += 1
        elif eligible(info, inn):
            groups.setdefault(_group(info), []).append(info.code)
    _check_session(inn, thumbprint, contour)
    return [
        Document(inn, group, tuple(values[start:start + introduce.MAX_PRODUCTS]), REASON)
        for group, values in groups.items()
        for start in range(0, len(values), introduce.MAX_PRODUCTS)
    ], circulating


def send(documents: list[Document], thumbprint: str,
         contour: Contour) -> tuple[list[Operation], int]:
    """Перепроверяет подтверждённые коды. Уже возвращённые исключаются."""
    operations: list[Operation] = []
    skipped = 0
    for document in documents:
        document.render()
        _check_session(document.inn, thumbprint, contour)
        fresh = {info.code: info for info in service.check_exact(document.codes, contour)}
        remaining: list[str] = []
        for code in document.codes:
            info = fresh.get(code)
            if info and info.found and info.valid and info.state is CodeState.INTRODUCED:
                skipped += 1
            elif info and eligible(info, document.inn) and _group(info) == document.group:
                remaining.append(code)
            else:
                raise ValueError("Часть кодов изменила статус или не подтверждена. "
                                 "Проверьте список и журнал документов.")
        if remaining:
            _check_session(document.inn, thumbprint, contour)
            operations.append(_submit(replace(document, codes=tuple(remaining)), thumbprint, contour))
    return operations, skipped


def _submit(document: Document, thumbprint: str, contour: Contour) -> Operation:
    operation = store.create(Operation(
        kind=OperationKind.RETURN, status=OperationStatus.SENDING, contour=contour,
        product_group=document.group, codes=list(document.codes), reason=document.reason,
        comment=REASON_TITLE, certificate=service.current().owner,
    ))

    def created(doc_id: str) -> None:
        operation.document_id = doc_id
        operation.status = OperationStatus.SENT
        operation.sent_at = datetime.now()
        store.update(operation)

    try:
        result = introduce.send(document, thumbprint, document.group, contour, on_created=created)
    except (introduce.IntroduceProblem, crypto.CryptoUnavailable, crypto.SigningFailed,
            transport.AuthRequired) as error:
        operation.status = OperationStatus.FAILED
        operation.error = str(error)
        return store.update(operation)
    except transport.MarkingError as error:
        if operation.document_id:
            return operation
        known_failure = error.status in (400, 401, 403, 404, 422, 429)
        operation.status = OperationStatus.FAILED if known_failure else OperationStatus.SENT
        operation.error = str(error)
        return store.update(operation)

    status = result.status
    state = (
        OperationStatus.DONE if status.done else
        OperationStatus.REJECTED if status.failed else OperationStatus.SENT
    )
    return store.update_document_status(
        operation.id, operation.document_id, state, "" if status.done else status.text,
        datetime.now(),
    ) or operation
