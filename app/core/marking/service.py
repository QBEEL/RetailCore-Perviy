"""Сценарии маркировки: вход, проверка кодов, журнал операций, реквизиты СУЗ.

Интерфейс вызывает только эти функции — они рассчитаны на работу из фоновой
задачи и сообщают о ходе через `progress`. Проверка кодов ничего не меняет в
ГИС МТ, поэтому она сделана первой: на ней обкатываются подпись, токен и
удержание темпа, а цена ошибки нулевая.

Разбор ответа вынесен в `_info`: состав полей у разных товарных групп
отличается, и вся разница собрана в одном месте, а не размазана по коду.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Iterable, Sequence

from . import codes as codes_module
from . import application, crypto, introduce, issue, orders as orders_module, session, store, suz, transport
from .models import (
    BATCH_SIZE,
    SET_PACKAGE_TYPES,
    CodeInfo,
    CodeState,
    Contour,
    Operation,
    OperationKind,
    OperationStatus,
    PermitDoc,
    ProductGroup,
    parse_state,
)

Progress = Callable[[int, int], None]

# Метод сведений о кодах True API. Тело запроса — голый массив строк, а не
# объект: на объект сервер отвечает «Cannot deserialize value of type ArrayList».
CHECK_PATH = "/cises/info"

# Ненайденный код делает ответ целиком четырёхсоточетвёртым, хотя тело при этом
# полноценное: по каждому коду свой разбор. Это и есть результат проверки —
# считать его ошибкой нельзя.
CHECK_TOLERATE = (404,)


def certificates() -> list[crypto.Certificate]:
    """Личные сертификаты. Пустой список означает, что подписывать нечем."""
    if not crypto.available():
        return []
    return crypto.certificates()


def crypto_available() -> bool:
    return crypto.available()


def organisations(thumbprint: str,
                  contour: Contour = Contour.SANDBOX) -> list[session.Organisation]:
    """За кого может действовать сертификат. Обращается к закрытому ключу."""
    return session.organisations(thumbprint, contour)


def sign_in(thumbprint: str, inn: str = "",
            contour: Contour = Contour.SANDBOX,
            organisation: str = "") -> session.Session:
    """Вход по сертификату. Может открыть окно ввода пароля к ключу.

    `inn` обязателен, если сертификат действует за несколько организаций —
    список берётся из `organisations`.
    """
    return session.sign_in(thumbprint, inn, contour, organisation)


def needs_organisation(error: object) -> bool:
    """Отказ ли это из-за невыбранной организации.

    Нужно интерфейсу: на такой отказ он открывает выбор, а не показывает
    пользователю сообщение, из которого непонятно, что делать дальше.
    """
    return session.needs_organisation(error)


def sign_out() -> None:
    session.sign_out()


def signed_in() -> bool:
    return session.session.active


def current() -> session.Session:
    return session.session


# --- станция управления заказами -----------------------------------------------

def suz_credentials(contour: Contour = Contour.SANDBOX) -> suz.Credentials:
    """Сохранённые реквизиты СУЗ этого контура."""
    return suz.load(contour)


def save_suz(credentials: suz.Credentials,
             contour: Contour = Contour.SANDBOX) -> suz.Credentials:
    return suz.save(credentials, contour)


def forget_suz(contour: Contour = Contour.SANDBOX) -> None:
    suz.forget(contour)


def suz_profiles(contour: Contour = Contour.SANDBOX) -> list[suz.Profile]:
    """Профили СУЗ этого контура: по организации на каждый."""
    return suz.profiles(contour)


def save_suz_profile(name: str, credentials: suz.Credentials,
                     contour: Contour = Contour.SANDBOX, inn: str = "",
                     organisation: str = "") -> suz.Profile:
    return suz.save_profile(name, credentials, contour, inn, organisation)


def forget_suz_profile(name: str, contour: Contour = Contour.SANDBOX) -> bool:
    return suz.forget_profile(name, contour)


def use_suz_profile(name: str,
                    contour: Contour = Contour.SANDBOX) -> suz.Profile | None:
    """Профиль становится действующим набором реквизитов контура."""
    return suz.use_profile(name, contour)


def suz_ready(contour: Contour = Contour.SANDBOX) -> bool:
    """Заполнены ли реквизиты. О том, приняты ли они, говорит только проверка."""
    return suz.known(contour)


def suz_sign_in(credentials: suz.Credentials, thumbprint: str, inn: str = "",
                contour: Contour = Contour.SANDBOX) -> suz.Credentials:
    """Получает токен СУЗ по сертификату и возвращает реквизиты с ним.

    Обращается к закрытому ключу — КриптоПро может спросить пароль к
    контейнеру, поэтому вызывается из фоновой задачи. Сохранение остаётся за
    интерфейсом: он же решает, что делать с полученным токеном.
    """
    return suz.renewed(credentials, suz.sign_in(thumbprint, inn, contour,
                                                credentials.connection_id))


def with_fresh_token(
    credentials: suz.Credentials,
    contour: Contour,
    thumbprint: str,
    inn: str,
    call: Callable[[suz.Credentials], Any],
) -> tuple[Any, suz.Credentials]:
    """Выполняет обращение к СУЗ, переживая протухший токен.

    Токен СУЗ живёт десять часов, и до сих пор его продление означало сходить в
    другую программу и нажать там «Тест». Это не работа человека: сертификат у
    нас есть, вход по нему устроен, и добыть новый токен приложение может само.

    Обновление одно: если и со свежим токеном отказ, дело не в сроке, а в
    правах или реквизитах, и крутить цикл незачем. На отказ по учётным данным
    сервер запроса не исполнил, поэтому повтор не создаёт второй операции.

    Возвращается пара «результат и реквизиты, с которыми получилось»: токен мог
    смениться, и интерфейс обязан показать тот, что теперь настоящий.
    """
    try:
        return call(credentials), credentials
    except transport.MarkingError as error:
        if not thumbprint or not suz.stale(error):
            raise
    fresh = suz.save(
        suz.renewed(credentials, suz.sign_in(thumbprint, inn, contour,
                                             credentials.connection_id)),
        contour)
    return call(fresh), fresh


def check_suz(credentials: suz.Credentials,
              contour: Contour = Contour.SANDBOX, thumbprint: str = "",
              inn: str = "") -> tuple[str, suz.Credentials]:
    """Проверяет связь с СУЗ. Ничего не заказывает и не меняет.

    Обращается к сети, поэтому вызывается из фоновой задачи — как и вход по
    сертификату. С сертификатом заодно обновляет протухший токен.
    """
    return with_fresh_token(credentials, contour, thumbprint, inn,
                            lambda ready: suz.check(ready, contour))


def restore_suz() -> None:
    """Применяет сохранённые адреса СУЗ до первого обращения к ней."""
    suz.restore()


def suz_orders(credentials: suz.Credentials,
               contour: Contour = Contour.SANDBOX, thumbprint: str = "",
               inn: str = "") -> tuple[list[orders_module.Order], suz.Credentials]:
    """Заказы кодов и остаток в буферах. Ничего не создаёт и кодов не тратит."""
    return with_fresh_token(credentials, contour, thumbprint, inn,
                            lambda ready: orders_module.orders(ready, contour))


def create_suz_order(request: orders_module.Request, credentials: suz.Credentials,
                     contour: Contour = Contour.SANDBOX, thumbprint: str = "",
                     inn: str = "") -> tuple[str, suz.Credentials]:
    """Заводит заказ кодов. Единственная здесь операция, которая тратит деньги.

    Заказ подписывается сертификатом — СУЗ без подписи его не принимает, —
    поэтому `thumbprint` здесь не необязательный довесок, как в чтении, а
    условие работы.

    Повтора внутри нет ни одного — ни на уровне транспорта, ни здесь. Токен при
    этом обновиться может: отказ по учётным данным приходит до того, как заказ
    заведён, и повтор после него — это первая попытка, а не вторая.
    """
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: orders_module.create(ready, request, thumbprint, contour))


def close_suz_order(credentials: suz.Credentials, order_id: str,
                    contour: Contour = Contour.SANDBOX, thumbprint: str = "",
                    inn: str = "") -> tuple[None, suz.Credentials]:
    """Закрывает заказ кодов. Необратимо: коды из него больше не выдаются."""
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: orders_module.close(ready, order_id, thumbprint, contour))


def close_suz_orders(credentials: suz.Credentials, order_ids: Sequence[str],
                     contour: Contour = Contour.SANDBOX, thumbprint: str = "",
                     inn: str = "") -> tuple[list[tuple[str, str]], suz.Credentials]:
    """Закрывает заказы по очереди и возвращает пары «номер и ошибка».

    Пустая ошибка — закрыт. Отказ по одному заказу (уже закрыт, нет прав) не
    останавливает остальные: человек выбрал пачку, чтобы не нажимать по одному,
    и бросать её на полпути из-за одного заказа значило бы вернуть ему эту работу.
    Токен, обновившийся по дороге, передаётся дальше — второй раз входить не нужно.
    """
    results: list[tuple[str, str]] = []
    for order_id in order_ids:
        try:
            _, credentials = close_suz_order(credentials, order_id, contour,
                                             thumbprint, inn)
            results.append((order_id, ""))
        except transport.MarkingError as error:
            results.append((order_id, str(error)))
    return results, credentials


def suz_product_info(credentials: suz.Credentials, order_id: str,
                     contour: Contour = Contour.SANDBOX, thumbprint: str = "",
                     inn: str = "") -> tuple[dict[str, issue.Product], suz.Credentials]:
    """Название и ТН ВЭД товаров заказа — для этикетки и документа оборота."""
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: issue.product_info(ready, order_id, contour))


def fetch_suz_codes(credentials: suz.Credentials, order_id: str, gtin: str,
                    quantity: int, contour: Contour = Contour.SANDBOX,
                    thumbprint: str = "", inn: str = "", *,
                    product: issue.Product | None = None, product_group: str = "",
                    release_method: str = "", cis_type: str = ""
                    ) -> tuple[issue.Batch, suz.Credentials]:
    """Забирает коды из буфера и сохраняет их на диск до возврата.

    Безвозвратная операция. Повтор после обновления токена безопасен: отказ по
    учётным данным приходит до выдачи, и первая попытка кодов не списала.
    """
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: issue.fetch(ready, order_id, gtin, quantity, contour,
                                  product=product, product_group=product_group,
                                  release_method=release_method, cis_type=cis_type))


def recover_suz_codes(credentials: suz.Credentials, order_id: str, gtin: str,
                      contour: Contour = Contour.SANDBOX, thumbprint: str = "",
                      inn: str = "", *, product: issue.Product | None = None,
                      product_group: str = "", release_method: str = "",
                      cis_type: str = ""
                      ) -> tuple[list[issue.Batch], suz.Credentials]:
    """Возвращает выданные ранее, но не сохранённые здесь блоки кодов."""
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: issue.recover(ready, order_id, gtin, contour, product=product,
                                    product_group=product_group,
                                    release_method=release_method, cis_type=cis_type))


def recover_order_codes(credentials: suz.Credentials, order_id: str,
                        gtins: Sequence[str], contour: Contour = Contour.SANDBOX,
                        thumbprint: str = "", inn: str = "", *,
                        product_group: str = "", release_method: str = "",
                        cis_type: str = ""
                        ) -> tuple[list[issue.Batch], suz.Credentials]:
    """Возвращает потерянные блоки по всем товарам заказа.

    Названия и ТН ВЭД подтягиваются из заказа, чтобы восстановленный блок
    печатался и вводился в оборот так же, как полученный обычным путём.
    """
    products, credentials = suz_product_info(credentials, order_id, contour,
                                             thumbprint, inn)
    restored: list[issue.Batch] = []
    for gtin in gtins:
        found, credentials = recover_suz_codes(
            credentials, order_id, gtin, contour, thumbprint, inn,
            product=products.get(gtin), product_group=product_group,
            release_method=release_method, cis_type=cis_type)
        restored.extend(found)
    return restored, credentials


ORDERING_READY = True


def send_set_application(batch: issue.Batch, credentials: suz.Credentials,
                         contour: Contour, thumbprint: str, inn: str = ""
                         ) -> tuple[str, suz.Credentials]:
    """Подаёт один отчёт о нанесении КИН с обновлением токена при отказе в авторизации."""
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: application.send(batch, ready, thumbprint, contour))


def set_application_status(report_id: str, credentials: suz.Credentials,
                           contour: Contour, thumbprint: str = "", inn: str = ""
                           ) -> tuple[tuple[str, str], suz.Credentials]:
    """Читает статус ранее отправленного отчёта, не создавая новый."""
    return with_fresh_token(
        credentials, contour, thumbprint, inn,
        lambda ready: application.status(report_id, ready, contour))


# --- проверка кодов ------------------------------------------------------------------

def check(
    raw_codes: Sequence[str],
    *,
    contour: Contour | None = None,
    use_cache: bool = True,
    progress: Progress | None = None,
    db_path: str | None = None,
) -> list[CodeInfo]:
    """Спрашивает у ГИС МТ, что она знает об этих кодах.

    Коды делятся на пачки по пятьдесят — это потолок одного запроса. Темп
    держит транспорт, здесь остаётся только показывать ход: на тысяче кодов
    это двадцать запросов и заметное время.

    `use_cache` подставляет ответы, полученные раньше. Он выключается, когда
    важна свежесть: состояние кода меняется, и вчерашний ответ про «в обороте»
    ничего не говорит о сегодняшнем.
    """
    where = contour or session.session.contour
    prepared = _prepare(raw_codes)
    if not prepared:
        return []

    known = store.known_checks(prepared, where, db_path) if use_cache else {}
    # Старые записи перепроверяем, если в них ещё нет данных о РД или
    # причины выбытия для кода, выведенного из оборота.
    known = {code: item for code, item in known.items()
             if (item.permits is not None or not item.found)
             and (item.state is not CodeState.RETIRED or item.withdraw_reason is not None)}
    missing = [code for code in prepared if code not in known]
    fetched: dict[str, CodeInfo] = {}
    total = len(missing)
    done = 0
    if progress:
        progress(0, total)

    for start in range(0, total, BATCH_SIZE):
        batch = missing[start:start + BATCH_SIZE]
        for item in _ask(batch, where):
            fetched[item.code] = item
        done += len(batch)
        if progress:
            progress(min(done, total), total)

    if fetched:
        store.remember_checks(list(fetched.values()), where, db_path)

    inn = session.session.inn
    result: list[CodeInfo] = []
    for code in prepared:
        item = fetched.get(code) or known.get(code) or CodeInfo(code=code)
        item.our_inn = inn
        result.append(item)
    return result


def _prepare(raw_codes: Iterable[str]) -> list[str]:
    """Приводит коды к виду, в котором их ждёт ГИС МТ, и убирает повторы.

    Криптохвост здесь и отрезается: система ждёт код идентификации, а на код с
    ключом и значением проверки отвечает отказом. Заодно исчезают повторы,
    неразличимые в исходном виде: один и тот же экземпляр, снятый сканером
    дважды, приходит с одинаковым хвостом, а вставленный из таблицы — без него.

    Порядок сохраняется: пользователь сканировал в своём порядке и в таком же
    ожидает увидеть результат.
    """
    seen: set[str] = set()
    prepared: list[str] = []
    for raw in raw_codes:
        code = codes_module.for_request(str(raw or ""))
        if code and code not in seen:
            seen.add(code)
            prepared.append(code)
    return prepared


def check_exact(codes: Sequence[str], contour: Contour) -> list[CodeInfo]:
    """Запрашивает идентификаторы из ответа ЧЗ без разбора и сокращения КИТУ."""
    return [
        item
        for start in range(0, len(codes), BATCH_SIZE)
        for item in _ask(codes[start:start + BATCH_SIZE], contour)
    ]


def _ask(batch: Sequence[str], contour: Contour) -> list[CodeInfo]:
    """Один запрос сведений. Пачка не длиннее тысячи кодов."""
    answer = session.authorized(
        lambda token: transport.post(
            "trueapi", CHECK_PATH, contour=contour,
            body=list(batch), token=token, tolerate=CHECK_TOLERATE))
    return _parse_check(answer, batch)


def _parse_check(answer: Any, batch: Sequence[str]) -> list[CodeInfo]:
    """Ответ проверки → список `CodeInfo`.

    Ответ приходит по-разному: то списком, то объектом со списком внутри под
    именем, зависящим от группы. Разбор терпит оба вида — иначе новая товарная
    группа ломала бы проверку целиком.
    """
    rows = _rows(answer)
    by_code: dict[str, CodeInfo] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = _info(row)
        if item.code:
            by_code[item.code] = item

    result: list[CodeInfo] = []
    for code in batch:
        item = by_code.get(code)
        if item is None:
            # Код ушёл в запрос, а в ответе его нет. Это не «всё хорошо»:
            # молча считать такой код исправным нельзя.
            item = CodeInfo(code=code, found=False)
            item.problems.append("система маркировки не ответила про этот код")
        result.append(item)
    return result


def _rows(answer: Any) -> list[Any]:
    if isinstance(answer, list):
        return answer
    if isinstance(answer, dict):
        for name in ("cises", "codes", "results", "data", "items"):
            value = answer.get(name)
            if isinstance(value, list):
                return value
    return []


def _info(row: dict) -> CodeInfo:
    """Одна запись ответа.

    Сведения о коде лежат вложенным объектом `cisInfo`, а признак неудачи —
    рядом с ним, на верхнем уровне. Оба слоя объединяются: искать поле сначала
    внутри, потом снаружи, — состав `cisInfo` по товарным группам отличается.
    """
    inner = row.get("cisInfo") if isinstance(row.get("cisInfo"), dict) else {}
    merged: dict = {**row, **inner}
    raw_code = _first(merged, ("cis", "requestedCis", "code", "km"))
    parsed = codes_module.parse(raw_code)
    raw_children = merged.get("child") or merged.get("children") or merged.get("sntins")
    children = (
        tuple(str(item).strip() for item in raw_children if str(item).strip())
        if isinstance(raw_children, list) else ()
    )
    package_type = _first(
        merged, ("packageType", "cisType", "packType", "generalPackageType", "package_type")
    ).strip().upper()
    general_package_type = _first(merged, ("generalPackageType",)).strip().upper()
    if general_package_type in SET_PACKAGE_TYPES:
        package_type = general_package_type
    item = CodeInfo(
        code=_first(merged, ("requestedCis", "cis", "code", "km")),
        gtin=_first(merged, ("gtin", "productGtin")) or parsed.gtin,
        serial=_first(merged, ("sgtin", "serialNumber", "serial")) or parsed.serial,
        state=parse_state(_first(merged, ("status", "state", "emissionState"))),
        owner_inn=_first(merged, ("ownerInn", "owner_inn", "inn")),
        owner_name=_first(merged, ("ownerName", "owner_name", "producerName")),
        product_name=_first(merged, ("productName", "product_name", "name")),
        product_group=_first(
            merged, ("productGroup", "pg", "product_group")
        ).strip().lower(),
        package_type=package_type,
        emission_type=_first(
            merged, ("emissionType", "releaseMethodType", "emission_type", "release_method")
        ).strip().upper(),
        children=children,
        withdraw_reason=_first(merged, ("withdrawReason",)).strip().upper(),
        status_ex=_first(merged, ("statusEx", "statusExt")).strip().upper(),
        raw=row,
    )
    error = _first(row, ("errorMessage", "error_message", "error"))
    code_of_error = _first(row, ("errorCode", "error_code"))
    item.found = _flag(merged, ("found", "isFound"),
                       default=not error and item.state is not CodeState.UNKNOWN)
    item.valid = _flag(merged, ("valid", "isValid", "verified"),
                       default=item.found and not error)
    if error:
        item.problems.append(f"{error} ({code_of_error})" if code_of_error else error)
    elif not item.valid:
        item.problems.append("код не признан системой маркировки")
    if item.found:
        item.permits, item.permit_exempt = _permits(merged)
    return item


def _permits(row: dict) -> tuple[list[PermitDoc], str]:
    """Разрешительные документы кода и основание, по которому они не нужны.

    Массив `certDoc` ГИС МТ не присылает вовсе, если у кода нет сведений о РД,
    поэтому его отсутствие у найденного кода — это ответ «документов нет», а
    не пропуск. Основание приходит, только если оно указано в карточке товара.
    """
    docs: list[PermitDoc] = []
    for entry in row.get("certDoc") or []:
        if not isinstance(entry, dict):
            continue
        group = str(entry.get("statusGroup") or "").strip()
        docs.append(PermitDoc(
            kind=str(entry.get("type") or ""),
            number=str(entry.get("number") or ""),
            date=str(entry.get("date") or ""),
            status_group=int(group) if group.isdigit() else None,
            color=str(entry.get("permitDocStatusGroup") or ""),
        ))
    details = row.get("certDocRequirementDetails")
    exempt = ""
    if isinstance(details, dict):
        exempt = str(details.get("notRequiredReason") or "") or "основание указано"
    return docs, exempt


def _first(row: dict, names: Sequence[str]) -> str:
    for name in names:
        value = row.get(name)
        if value not in (None, ""):
            return str(value)
    return ""


def _flag(row: dict, names: Sequence[str], *, default: bool) -> bool:
    for name in names:
        if name in row:
            return bool(row[name])
    return default


# --- журнал операций --------------------------------------------------------------

def history(limit: int = 200, db_path: str | None = None) -> list[Operation]:
    return store.recent(limit, db_path)


def start(
    kind: OperationKind,
    raw_codes: Sequence[str],
    *,
    group: ProductGroup | str = "",
    contour: Contour | None = None,
    reason: str = "",
    comment: str = "",
    db_path: str | None = None,
) -> Operation:
    """Заводит операцию черновиком — до всякого обращения к ГИС МТ.

    Возвращается запись с уже присвоенным идентификатором. Отправка идёт
    отдельным шагом, и между ними интерфейс успевает показать пользователю,
    что именно уходит.
    """
    operation = Operation(
        kind=kind,
        codes=_prepare(raw_codes),
        product_group=group.code if isinstance(group, ProductGroup) else str(group or ""),
        contour=contour or session.session.contour,
        reason=reason,
        comment=comment,
        certificate=session.session.owner,
    )
    return store.create(operation, db_path)


def warn_duplicates(operation: Operation, db_path: str | None = None) -> list[Operation]:
    """Не запускалась ли уже такая операция с тем же набором кодов."""
    return store.duplicates(operation.codes, operation.kind, db_path)


def record_check(
    raw_codes: Sequence[str],
    *,
    contour: Contour | None = None,
    comment: str = "",
    db_path: str | None = None,
) -> Operation:
    """Отмечает выполненную проверку в журнале.

    Проверка ничего не меняет в ГИС МТ, поэтому ждать по ней ответа нечего:
    запись заводится и тут же закрывается. Журнал нужен ей ради другого — по
    нему видно, что и когда спрашивали, а следующая такая же пачка узнаётся
    `warn_duplicates` как повтор.
    """
    operation = start(OperationKind.CHECK, raw_codes, contour=contour,
                      comment=comment, db_path=db_path)
    operation.status = OperationStatus.DONE
    operation.checked_at = datetime.now()
    return store.update(operation, db_path)


STATUS_POLLING_READY = True


def can_refresh(operation: Operation) -> bool:
    """Документы ГИС МТ с сохранённым номером; УПД опрашивает вкладка продажи."""
    return (operation.status.pending
            and operation.kind in (
                OperationKind.WITHDRAWAL,
                OperationKind.RETURN,
                OperationKind.REMARK,
                OperationKind.AGGREGATION,
                OperationKind.REAGGREGATION,
                OperationKind.DISAGGREGATION,
            )
            and bool(operation.document_id.strip() and operation.product_group.strip()))


def pending(db_path: str | None = None) -> list[Operation]:
    """Операции, ждущие ответа ГИС МТ."""
    return store.pending(db_path)


def refresh_pending(db_path: str | None = None,
                    progress: Progress | None = None) -> list[Operation]:
    """Опрашивает операции, ждущие ответа ГИС МТ.

    Только текущий контур и документы с известным номером. Обрыв связи не
    превращает отправленный документ в неотправленный. Незнакомые статусы
    сохраняются как текст, операция остаётся ожидающей.
    """
    if not STATUS_POLLING_READY:
        return []
    if not signed_in():
        return []
    contour = current().contour
    waiting = [item for item in store.pending(db_path)
               if can_refresh(item) and item.contour is contour]
    updated: list[Operation] = []
    for index, operation in enumerate(waiting, start=1):
        state = operation.status
        try:
            answer = introduce.status(operation.document_id, operation.product_group, contour)
            if answer.done:
                state, error = OperationStatus.DONE, ""
            elif answer.failed:
                state, error = OperationStatus.REJECTED, answer.text
            else:
                error = answer.text
        except transport.AuthRequired:
            raise
        except transport.MarkingError as failure:
            error = f"Статус не получен: {failure}"
        fresh = store.update_document_status(
            operation.id, operation.document_id, state, error, datetime.now(), db_path)
        if fresh is not None:
            updated.append(fresh)
        if progress:
            progress(index, len(waiting))
    return updated


def forget_checks(db_path: str | None = None) -> int:
    return store.forget_checks(db_path)
