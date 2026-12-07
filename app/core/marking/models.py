"""Маркировка: контуры, товарные группы, операции и их состояния.

Операция здесь — не вызов функции, а запись, переживающая перезапуск. ГИС МТ
отвечает «принято», а обработала она документ или отвергла, выясняется позже
опросом. Пока ответа нет, операция висит в состоянии «отправлена» — и это
самое опасное состояние из всех: повторная отправка того же набора кодов
означает второй вывод товара из оборота. Поэтому после перезапуска такую
операцию положено опрашивать, а не отправлять заново.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Iterable

# Ограничения API. Не «рекомендации по оптимизации», а потолок, вокруг которого
# строится вся отправка: пачка кодов делится на куски, куски идут с оглядкой на
# секундный лимит.
#
# Тысяча кодов на запрос — проверено ответом сервера: на пяти тысячах он
# отвечает «Слишком много КИ в запросе. Количество не должно превышать 1000».
BATCH_SIZE = 1000

# Полсотни запросов в секунду от одного участника оборота — из описания True API.
REQUESTS_PER_SECOND = 50


class Contour(str, Enum):
    """Где работаем. Песочница полностью повторяет боевой контур, но с
    ненастоящими данными, и ошибка там ничего не стоит."""

    SANDBOX = "sandbox"
    PRODUCTION = "production"

    @property
    def title(self) -> str:
        return "Песочница" if self is Contour.SANDBOX else "Боевой контур"

    @property
    def safe(self) -> bool:
        return self is Contour.SANDBOX


@dataclass(frozen=True, slots=True)
class ProductGroup:
    """Товарная группа.

    Хранится данными, а не константами в коде: групп два десятка, состав
    меняется распоряжениями правительства, и каждая новая не должна требовать
    правки модуля. `code` — то, что уходит в параметр `pg` запроса.
    """

    code: str
    title: str

    def __str__(self) -> str:
        return self.title


# Группы, интересные этому ассортименту. Список неполный намеренно: сюда
# дописывается то, чем действительно торгуют, а не весь перечень ЦРПТ.
GROUPS: tuple[ProductGroup, ...] = (
    ProductGroup("perfumery", "Духи и туалетная вода"),
    ProductGroup("cosmetics", "Косметика и бытовая химия"),
    ProductGroup("lp", "Товары лёгкой промышленности"),
    ProductGroup("shoes", "Обувные товары"),
    ProductGroup("otp", "Табачная продукция"),
    ProductGroup("milk", "Молочная продукция"),
    ProductGroup("water", "Упакованная вода"),
    ProductGroup("biologically_active_food_supplements", "Биологически активные добавки"),
    ProductGroup("antiseptic", "Антисептики"),
)

GROUP_BY_CODE: dict[str, ProductGroup] = {group.code: group for group in GROUPS}

# В ответах ГИС МТ (`/cises/info`) товарная группа 35 «Косметика и бытовая химия»
# возвращается под техническим кодом `chemistry`, а в программе и ряде методов
# обозначается как `cosmetics`. Оба кода относятся к одной товарной группе.
GROUP_ALIASES: dict[str, str] = {
    "chemistry": "cosmetics",
}


def group_of(code: Any) -> ProductGroup | None:
    if isinstance(code, ProductGroup):
        return code
    key = str(code or "").strip().lower()
    return GROUP_BY_CODE.get(key) or GROUP_BY_CODE.get(GROUP_ALIASES.get(key, ""))


def same_group(first: Any, second: Any) -> bool:
    """Относятся ли два кода товарной группы к одной и той же группе (с учётом синонимов ЧЗ)."""
    left = str(first.code if isinstance(first, ProductGroup) else first or "").strip().lower()
    right = str(second.code if isinstance(second, ProductGroup) else second or "").strip().lower()
    if not left or not right:
        return left == right
    return GROUP_ALIASES.get(left, left) == GROUP_ALIASES.get(right, right)


class OperationKind(str, Enum):
    """Что делаем. Проверка отделена от остальных: она ничего не меняет."""

    CHECK = "check"
    ACCEPT = "accept"
    SHIP = "ship"
    WITHDRAWAL = "withdrawal"
    RETURN = "return"
    REMARK = "remark"
    AGGREGATION = "aggregation"
    REAGGREGATION = "reaggregation"
    DISAGGREGATION = "disaggregation"

    @property
    def title(self) -> str:
        return KIND_TITLES[self]

    @property
    def read_only(self) -> bool:
        """Меняет ли операция что-нибудь в ГИС МТ."""
        return self is OperationKind.CHECK

    @property
    def reversible(self) -> bool:
        """Можно ли отыграть назад штатными средствами.

        У вывода из оборота отмена предусмотрена не для всех причин, а
        перемаркировка порождает новый код взамен старого — оба помечены
        необратимыми, и интерфейс обязан спрашивать подтверждение.
        """
        return self in (OperationKind.CHECK, OperationKind.ACCEPT, OperationKind.SHIP)


KIND_TITLES: dict[OperationKind, str] = {
    OperationKind.CHECK: "Проверка кодов",
    OperationKind.ACCEPT: "Приёмка",
    OperationKind.SHIP: "Отгрузка",
    OperationKind.WITHDRAWAL: "Вывод из оборота",
    OperationKind.RETURN: "Возврат в оборот",
    OperationKind.REMARK: "Перемаркировка",
    OperationKind.AGGREGATION: "Формирование набора",
    OperationKind.REAGGREGATION: "Изъятие кодов из упаковки",
    OperationKind.DISAGGREGATION: "Расформирование набора",
}


class OperationStatus(str, Enum):
    """Состояние операции.

    `SENT` — документ принят ГИС МТ, но результат неизвестен. Из этого
    состояния выходят только опросом; повторная отправка запрещена.
    """

    DRAFT = "draft"
    SENDING = "sending"
    SENT = "sent"
    DONE = "done"
    REJECTED = "rejected"
    FAILED = "failed"

    @property
    def title(self) -> str:
        return STATUS_TITLES[self]

    @property
    def final(self) -> bool:
        return self in (OperationStatus.DONE, OperationStatus.REJECTED)

    @property
    def pending(self) -> bool:
        """Ждёт ответа ГИС МТ — такие операции опрашиваются при открытии вкладки."""
        return self in (OperationStatus.SENDING, OperationStatus.SENT)

    @property
    def resendable(self) -> bool:
        """Можно ли отправить заново.

        Только то, что заведомо не доехало. `SENDING` сюда не входит: обрыв на
        отправке не означает, что сервер её не принял, и повтор вслепую — это
        второй вывод товара из оборота.
        """
        return self in (OperationStatus.DRAFT, OperationStatus.FAILED)


STATUS_TITLES: dict[OperationStatus, str] = {
    OperationStatus.DRAFT: "Черновик",
    OperationStatus.SENDING: "Отправляется",
    OperationStatus.SENT: "Ждёт обработки",
    OperationStatus.DONE: "Выполнена",
    OperationStatus.REJECTED: "Отклонена",
    OperationStatus.FAILED: "Не отправлена",
}


class CodeState(str, Enum):
    """Состояние кода маркировки в ГИС МТ.

    Значения ГИС МТ приходят строками и по группам различаются, поэтому
    перечисление своё, а сопоставление живёт в `parse_state`. Неизвестное
    значение становится `UNKNOWN`, а не ломает разбор ответа: система
    добавляет состояния, и приложение обязано это переживать.
    """

    EMITTED = "emitted"
    APPLIED = "applied"
    INTRODUCED = "introduced"
    WRITTEN_OFF = "written_off"
    RETIRED = "retired"
    DISAGGREGATED = "disaggregated"
    UNKNOWN = "unknown"

    @property
    def title(self) -> str:
        return CODE_STATE_TITLES[self]

    @property
    def sellable(self) -> bool:
        return self is CodeState.INTRODUCED


CODE_STATE_TITLES: dict[CodeState, str] = {
    CodeState.EMITTED: "Эмитирован",
    CodeState.APPLIED: "Нанесён",
    CodeState.INTRODUCED: "В обороте",
    CodeState.WRITTEN_OFF: "Списан",
    CodeState.RETIRED: "Выведен из оборота",
    CodeState.DISAGGREGATED: "Расформирован",
    CodeState.UNKNOWN: "Неизвестно",
}

# Как значения ГИС МТ ложатся на перечисление. Регистр приводится к нижнему:
# в разных группах одно и то же состояние приходит по-разному.
_STATE_ALIASES: dict[str, CodeState] = {
    "emitted": CodeState.EMITTED,
    "applied": CodeState.APPLIED,
    "introduced": CodeState.INTRODUCED,
    "introduced_into_circulation": CodeState.INTRODUCED,
    "in_circulation": CodeState.INTRODUCED,
    "written_off": CodeState.WRITTEN_OFF,
    "retired": CodeState.RETIRED,
    "withdrawn": CodeState.RETIRED,
    "withdrawn_from_circulation": CodeState.RETIRED,
    "disaggregated": CodeState.DISAGGREGATED,
    "disaggregation": CodeState.DISAGGREGATED,
}


def parse_state(value: Any) -> CodeState:
    return _STATE_ALIASES.get(str(value or "").strip().lower(), CodeState.UNKNOWN)


SET_PACKAGE_TYPES = frozenset({"SET", "PRODUCT_SET", "LEVEL1"})


class PermitState(str, Enum):
    """Что с разрешительной документацией (РД) кода: декларацией, сертификатом.

    Сведения о РД записываются в сам код при вводе в оборот. 1С на приёмке
    требует у кода действующий РД и на код без него отвечает «Некорректный
    статус РД — статус неизвестен», хотя сам код в обороте и ГИС МТ его
    пропускает. Исправить это может только тот, кто вводил код в оборот.
    """

    VALID = "valid"
    # Документ есть, но реестр его не подтвердил: «неизвестный статус» или
    # аварийный режим. ГИС МТ такое пропускает, 1С может не принять.
    UNCONFIRMED = "unconfirmed"
    # Жёлтая группа: истёк, приостановлен. Оборот разрешён, ввод — нет.
    LAPSED = "lapsed"
    INVALID = "invalid"
    MISSING = "missing"
    EXEMPT = "exempt"
    SET_CONTENTS = "set_contents"
    # Сведений нет: ответ получен до того, как РД стали разбирать, или код не
    # найден. Это не «РД нет» — это «не спрашивали».
    UNKNOWN = "unknown"

    @property
    def title(self) -> str:
        return PERMIT_STATE_TITLES[self]

    @property
    def troubled(self) -> bool:
        """Повод разбираться до приёмки: 1С такой код, скорее всего, не примет."""
        return self not in (PermitState.VALID, PermitState.EXEMPT, PermitState.UNKNOWN,
                            PermitState.SET_CONTENTS)

    @property
    def remark(self) -> str:
        """Замечание к коду; пусто, если с РД всё в порядке или о нём не знаем."""
        return PERMIT_STATE_REMARKS.get(self, "")


PERMIT_STATE_REMARKS: dict[PermitState, str] = {
    PermitState.MISSING: "нет разрешительного документа (РД) — 1С не примет",
    PermitState.INVALID: "разрешительный документ недействителен — 1С не примет",
    PermitState.LAPSED: "разрешительный документ истёк или приостановлен",
    PermitState.UNCONFIRMED: "статус разрешительного документа неизвестен",
}

PERMIT_STATE_TITLES: dict[PermitState, str] = {
    PermitState.VALID: "Есть",
    PermitState.UNCONFIRMED: "Статус неизвестен",
    PermitState.LAPSED: "Истёк / приостановлен",
    PermitState.INVALID: "Недействителен",
    PermitState.MISSING: "Нет",
    PermitState.EXEMPT: "Не требуется",
    PermitState.SET_CONTENTS: "НАБОР — проверьте наличие ДС у товаров в составе",
    PermitState.UNKNOWN: "—",
}

# Справочник True API «Группы статусов разрешительных документов». Номера
# групп, а не цвета: цвет в ответе есть не всегда. Номер, которого здесь нет,
# считается жёлтым — новая группа должна насторожить, а не пройти молча.
_GREEN_GROUPS = frozenset({1})
_UNCONFIRMED_GROUPS = frozenset({4, 6, 26, 27, 28, 29, 30})
_RED_GROUPS = frozenset({3, 16, 17, 18, 19, 20})
_COLOR_STATES: dict[str, PermitState] = {
    "green": PermitState.VALID,
    "yellow": PermitState.LAPSED,
    "sand": PermitState.LAPSED,
    "amber": PermitState.LAPSED,
    "red": PermitState.INVALID,
}

# Почему документ в жёлтой группе. «Истёк / приостановлен» одной строкой путает:
# у группы 7 документ может действовать, а в коде вписаны не те номер или дата.
_LAPSED_REASONS: dict[int, str] = {
    2: "приостановлен",
    7: "не найден в реестре: номер или дата в коде не совпали с реестром",
    11: "истёк срок действия",
}

PERMIT_KIND_TITLES: dict[str, str] = {
    "CONFORMITY_DECLARATION": "Декларация о соответствии",
    "CONFORMITY_CERTIFICATE": "Сертификат соответствия",
    "CONFORMITY_CERTIFICATE_OR_DECLARATION": "Сертификат или декларация",
    "STATE_REGISTRATION_CERTIFICATE": "Свидетельство о госрегистрации",
    "REGISTRATION_CERTIFICATE": "Регистрационное удостоверение",
}

# Чем лучше, тем раньше: у кода бывает десяток документов, и судят о нём по
# лучшему из них.
_PERMIT_ORDER = (PermitState.VALID, PermitState.UNCONFIRMED, PermitState.LAPSED,
                 PermitState.INVALID)


@dataclass(slots=True)
class PermitDoc:
    """Один разрешительный документ кода, как его вернула ГИС МТ."""

    kind: str = ""
    number: str = ""
    date: str = ""
    status_group: int | None = None
    color: str = ""

    @property
    def state(self) -> PermitState:
        if self.status_group is not None:
            if self.status_group in _GREEN_GROUPS:
                return PermitState.VALID
            if self.status_group in _UNCONFIRMED_GROUPS:
                return PermitState.UNCONFIRMED
            if self.status_group in _RED_GROUPS:
                return PermitState.INVALID
            return PermitState.LAPSED
        return _COLOR_STATES.get(self.color.strip().lower(), PermitState.UNCONFIRMED)

    @property
    def reason(self) -> str:
        """Почему документ не зелёный, если это известно по номеру группы."""
        return _LAPSED_REASONS.get(self.status_group or 0, "")

    @property
    def title(self) -> str:
        kind = PERMIT_KIND_TITLES.get(self.kind, self.kind or "Документ")
        date = f" от {self.date[:10]}" if self.date else ""
        state = self.state
        if state is PermitState.LAPSED:
            detail = self.reason or f"{state.title.lower()} (группа {self.status_group})"
        else:
            detail = state.title.lower()
        return f"{kind} {self.number}{date} · {detail}"


@dataclass(slots=True)
class CodeInfo:
    """Что ГИС МТ знает о коде. Ответ проверки, сложенный в свой тип."""

    code: str = ""
    gtin: str = ""
    serial: str = ""
    state: CodeState = CodeState.UNKNOWN
    valid: bool = False
    found: bool = False
    owner_inn: str = ""
    owner_name: str = ""
    product_name: str = ""
    expires_at: datetime | None = None
    problems: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    # ИНН, с которым сравнивается владелец кода. Берётся из сертификата, под
    # которым выполнен вход, и заполняется при разборе ответа.
    our_inn: str = ""
    # Разрешительные документы кода. `None` — сведений нет (см.
    # `PermitState.UNKNOWN`), пустой список — ГИС МТ ответила, что их нет.
    permits: list[PermitDoc] | None = None
    # Почему РД не нужен, если в карточке товара указано такое основание.
    permit_exempt: str = ""
    # Сведения о товарной группе, типе упаковки (UNIT / SET / GROUP / BOX),
    # способе выпуска (LOCAL / PRODUCTION / FOREIGN / REMAINS) и вложениях
    # набора — приходят в `/cises/info` и нужны при формировании наборов.
    product_group: str = ""
    package_type: str = ""
    emission_type: str = ""
    children: tuple[str, ...] = ()
    withdraw_reason: str | None = None
    status_ex: str = ""

    @property
    def parent_code(self) -> str:
        """Код агрегата из свежего ответа ЧЗ."""
        raw = self.raw if isinstance(self.raw, dict) else {}
        inner = raw.get("cisInfo")
        source = inner if isinstance(inner, dict) and "parent" in inner else raw
        return str(source.get("parent") or "").strip()

    @property
    def ours(self) -> bool:
        """Наш ли это код. Чужой в приёмке — повод остановиться и разобраться."""
        return bool(self.owner_inn) and self.our_inn.strip() == self.owner_inn.strip()

    @property
    def permit_state(self) -> PermitState:
        if self.found and self.package_type in SET_PACKAGE_TYPES:
            return PermitState.SET_CONTENTS
        if self.permits is None:
            return PermitState.UNKNOWN
        if not self.permits:
            return PermitState.EXEMPT if self.permit_exempt else PermitState.MISSING
        states = {doc.state for doc in self.permits}
        return next(state for state in _PERMIT_ORDER if state in states)

    @property
    def remarks(self) -> list[str]:
        """Замечания для таблицы и выгрузки: ответ системы и вывод о РД.

        Вывод о РД не кладётся в `problems`: те приходят из ответа и не
        хранятся в кэше, а РД хранится и после чтения из кэша должен давать то
        же замечание.
        """
        notes = list(self.problems)
        state = self.permit_state
        if state is PermitState.LAPSED:
            # Причина из самого документа: «не найден в реестре» требует от
            # поставщика совсем другого, чем «истёк».
            reasons = list(dict.fromkeys(
                doc.reason for doc in self.permits or []
                if doc.state is PermitState.LAPSED and doc.reason))
            if reasons:
                notes.append("разрешительный документ " + "; ".join(reasons))
                return notes
        if remark := state.remark:
            notes.append(remark)
        return notes

    @property
    def title(self) -> str:
        return self.product_name or f"{self.gtin} · {self.serial}"


@dataclass(slots=True)
class Operation:
    """Операция с кодами — то, что переживает перезапуск приложения."""

    id: int = 0
    # Собственный идентификатор, присвоенный до отправки. По нему операция
    # узнаётся, если ответ не доехал: повтор запрещён, состояние выясняется
    # опросом.
    local_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    kind: OperationKind = OperationKind.CHECK
    product_group: str = ""
    contour: Contour = Contour.SANDBOX
    status: OperationStatus = OperationStatus.DRAFT
    # Идентификатор документа в ГИС МТ. Появляется после приёма и служит
    # ключом опроса.
    document_id: str = ""
    codes: list[str] = field(default_factory=list)
    reason: str = ""
    comment: str = ""
    error: str = ""
    author: str = ""
    certificate: str = ""
    created_at: datetime | None = None
    sent_at: datetime | None = None
    checked_at: datetime | None = None

    @property
    def group(self) -> ProductGroup | None:
        return group_of(self.product_group)

    @property
    def size(self) -> int:
        return len(self.codes)

    @property
    def batches(self) -> int:
        """На сколько запросов разойдётся операция при отправке."""
        return (len(self.codes) + BATCH_SIZE - 1) // BATCH_SIZE

    @property
    def title(self) -> str:
        group = self.group
        where = "" if self.contour is Contour.PRODUCTION else " · песочница"
        return (f"{self.kind.title} · {self.size} кодов"
                f"{f' · {group.title}' if group else ''}{where}")

    @property
    def dangerous(self) -> bool:
        """Требует явного подтверждения перед отправкой."""
        return not self.kind.reversible and self.contour is Contour.PRODUCTION


def fingerprint(codes: Iterable[str]) -> str:
    """Отпечаток набора кодов — защита от повторной отправки того же самого.

    Считается по отсортированному множеству: порядок сканирования значения не
    имеет, а вот повтор набора значит, что операцию запускают второй раз.
    Сравнивать списки целиком нельзя — в базе они лежат текстом, и один
    переставленный код сделал бы наборы «разными».
    """
    unique = sorted({str(code).strip() for code in codes if str(code).strip()})
    digest = hashlib.sha256("\n".join(unique).encode("utf-8")).hexdigest()
    return digest[:32]
