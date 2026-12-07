"""Маркировка: транспорт, вход, журнал операций и проверка кодов.

Сеть здесь не трогается: транспорт подменяется, а часы и сон передаются
снаружи — иначе проверка выдержки темпа шла бы в реальном времени.
"""
from __future__ import annotations

import pytest

from app.core.marking import (
    BATCH_SIZE,
    CodeState,
    Contour,
    OperationKind,
    OperationStatus,
    PermitDoc,
    PermitState,
    fingerprint,
    group_of,
    parse_state,
)
from app.core.marking import service, session, store, transport
from app.core.marking.models import Operation
from app.core.marking.transport import Limiter


# --- удержание темпа ------------------------------------------------------------

class Clock:
    """Часы, которыми управляет тест."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def test_limiter_lets_the_whole_quota_through_at_once():
    """Квота тратится пачкой, а не размазывается паузами между запросами."""
    clock = Clock()
    limiter = Limiter(limit=5, window=60.0, clock=clock.time, sleep=clock.sleep)

    for _ in range(5):
        limiter.take()

    assert clock.slept == []


def test_limiter_waits_when_quota_is_spent():
    clock = Clock()
    limiter = Limiter(limit=3, window=60.0, clock=clock.time, sleep=clock.sleep)
    for _ in range(3):
        limiter.take()

    limiter.take()

    assert clock.slept, "четвёртый запрос обязан был выждать"
    assert clock.now >= 60.0


def test_limiter_forgets_old_marks():
    """Окно скользящее: как только оно проехало, квота свободна снова."""
    clock = Clock()
    limiter = Limiter(limit=2, window=60.0, clock=clock.time, sleep=clock.sleep)
    limiter.take()
    limiter.take()
    clock.now += 61.0

    limiter.take()

    assert clock.slept == []


# --- адреса ---------------------------------------------------------------------

def test_unknown_contour_refuses_instead_of_guessing():
    """Незаполненный адрес обязан отказать, а не увести запрос в бой."""
    transport.configure("trueapi", Contour.SANDBOX, "")
    try:
        with pytest.raises(transport.MarkingError, match="Не задан адрес"):
            transport.url("trueapi", "/x", Contour.SANDBOX)
    finally:
        transport.configure("trueapi", Contour.SANDBOX,
                            "https://markirovka.sandbox.crptech.ru")


def test_production_and_sandbox_are_different_hosts():
    live = transport.url("trueapi", "/auth/cert/key", Contour.PRODUCTION)
    test = transport.url("trueapi", "/auth/cert/key", Contour.SANDBOX)

    assert live != test
    assert "sandbox" in test


def test_two_systems_have_their_own_prefixes():
    """ГИС МТ и True API — разные системы, а не разные пути одной.

    True API живёт под третьей версией в собственном разделе: по `/api/v4` оба
    хоста отвечают 403. Адреса проверены обращением, а не взяты из описания.
    """
    ismp = transport.url("ismp", "/auth/cert/key", Contour.PRODUCTION)
    true_api = transport.url("trueapi", "/auth/key", Contour.PRODUCTION)

    assert ismp == "https://ismp.crpt.ru/api/v3/auth/cert/key"
    assert true_api == "https://markirovka.crpt.ru/api/v3/true-api/auth/key"


# --- ошибки ---------------------------------------------------------------------

def test_401_asks_for_a_new_sign_in():
    error = transport._failure(401)

    assert isinstance(error, transport.AuthRequired)
    assert error.status == 401


def test_429_is_told_apart_from_other_refusals():
    error = transport._failure(429)

    assert isinstance(error, transport.RateLimited)


def test_error_text_is_taken_from_the_answer():
    error = transport._failure(400, b'{"error_message": "\xd0\x9a\xd0\xbe\xd0\xb4"}')

    assert "Код" in str(error)


def test_plain_text_error_hides_bearer_token():
    error = transport._failure(400, b"Invalid token: test-token",
                               content_type="text/plain; charset=utf-8", token="test-token")
    assert str(error) == "Invalid token: [скрыто]"


def test_retries_do_not_repeat_a_rejected_document(monkeypatch):
    """Четырёхсотые не повторяются: принятый повтор — вторая операция."""
    calls = []

    def refuse(prepared, tolerate=()):
        calls.append(prepared)
        raise transport.MarkingError("отказано", 400)

    monkeypatch.setattr(transport, "_send", refuse)
    transport.limiter.reset()
    with pytest.raises(transport.MarkingError):
        transport.request("POST", "trueapi", "/x", contour=Contour.SANDBOX,
                          body={}, sleep=lambda _: None)

    assert len(calls) == 1


def test_server_errors_are_retried(monkeypatch):
    calls = []

    def stumble(prepared, tolerate=()):
        calls.append(prepared)
        if len(calls) < 3:
            raise transport.MarkingError("сервер прилёг", 503)
        return {"ok": True}

    monkeypatch.setattr(transport, "_send", stumble)
    transport.limiter.reset()
    answer = transport.request("GET", "trueapi", "/x", contour=Contour.SANDBOX,
                               sleep=lambda _: None)

    assert answer == {"ok": True}
    assert len(calls) == 3


# --- вход -----------------------------------------------------------------------

def _fake_certificate(monkeypatch):
    monkeypatch.setattr(session.crypto, "find",
                        lambda t: session.crypto.Certificate(
                            thumbprint=t, subject="CN=Иванов, ИНН=123",
                            has_private_key=True))


def test_sign_in_signs_the_string_and_names_the_organisation(monkeypatch):
    """Вход — это подпись присланной строки плюс ИНН, за кого действуем."""
    signed, posted = {}, {}
    _fake_certificate(monkeypatch)

    def sign(data, thumbprint):
        signed["data"] = data
        return "подпись-base64"

    monkeypatch.setattr(session.crypto, "sign", sign)
    monkeypatch.setattr(session.transport, "get",
                        lambda *a, **k: {"uuid": "u-1", "data": "случайная-строка"})

    def post(system, path, **kwargs):
        posted.update(path=path, body=kwargs.get("body"))
        return {"token": "legacy.jwt.token", "uuidToken": "123e4567-e89b-12d3-a456-426655440000"}

    monkeypatch.setattr(session.transport, "post", post)

    result = session.sign_in("ABC", "250101802801", Contour.SANDBOX, "ИП Саух")

    assert signed["data"] == "случайная-строка"
    assert posted["path"] == "/auth/simpleSignIn"
    assert posted["body"]["inn"] == "250101802801"
    assert posted["body"]["unitedToken"] is True
    assert result.token == "123e4567-e89b-12d3-a456-426655440000"
    assert result.organisation == "ИП Саух"
    session.sign_out()


def test_several_organisations_ask_which_one():
    """Сертификат по МЧД действует за несколько лиц — сервер требует выбрать."""
    with pytest.raises(transport.MarkingError, match="несколько организаций"):
        session._token({"mchdUser": True, "organisations": [
            {"inn": "1", "fullName": "ИП Первый"},
            {"inn": "2", "fullName": "ИП Второй"}]})


def test_missing_inn_is_told_apart_from_other_refusals():
    """Текст боевого контура — дословно, вместе с его же опечаткой.

    Отличить этот отказ можно только по сообщению: код ответа у него такой же
    четырёхсотый, как у неверной подписи или у чужого сертификата.
    """
    assert session.needs_organisation(
        "Невозможно однозначно определить под какой организацией выполняется "
        "авторизация. Укажите запросе INN.")
    assert session.needs_organisation(
        "Сертификат действует за несколько организаций — укажите, под какой "
        "входить: ИП Иванов")
    assert not session.needs_organisation("Подпись невалидна. Код ошибки: 2")
    assert not session.needs_organisation("Пользователь не найден")


def test_organisations_come_from_gismt(monkeypatch):
    """Список, за кого действует сертификат, отдаёт ГИС МТ, а не True API."""
    _fake_certificate(monkeypatch)
    monkeypatch.setattr(session.crypto, "sign", lambda d, t: "подпись")
    monkeypatch.setattr(session.transport, "get",
                        lambda *a, **k: {"uuid": "u", "data": "строка"})
    monkeypatch.setattr(session.transport, "post", lambda *a, **k: {
        "mchdUser": True,
        "organisations": [{"inn": "250101802801", "fullName": "САУХ ИВАН"}]})

    found = session.organisations("ABC", Contour.PRODUCTION)

    assert [(o.inn, o.name) for o in found] == [("250101802801", "САУХ ИВАН")]


def test_token_expiry_survives_a_silent_server(monkeypatch):
    """Срок жизни токена в описаниях расходится — своё значение обязано быть."""
    from datetime import datetime

    without = session._expiry({"token": "x"})

    assert without > datetime.now()


def test_expiry_uses_the_server_value_when_given():
    from datetime import datetime, timedelta

    given = session._expiry({"expires_in": 36000})

    assert given > datetime.now() + timedelta(hours=9)


def test_expired_token_is_refused_without_a_certificate():
    session.sign_out()
    with pytest.raises(transport.AuthRequired):
        session.token()


def test_401_triggers_exactly_one_retry(monkeypatch):
    attempts = []

    monkeypatch.setattr(session, "token", lambda system="trueapi": "т")

    def always_denied(token):
        attempts.append(token)
        raise transport.AuthRequired("протух", 401)

    with pytest.raises(transport.AuthRequired):
        session.authorized(always_denied)

    assert len(attempts) == 2, "повтор ровно один, цикл крутить незачем"


# --- журнал операций --------------------------------------------------------------

def _operation(codes=("код-1", "код-2"), kind=OperationKind.WITHDRAWAL):
    return Operation(kind=kind, codes=list(codes), contour=Contour.SANDBOX)


def test_operation_is_written_before_it_is_sent(tmp_path):
    """Сначала запись, потом ГИС МТ: обрыв не должен стереть след."""
    path = str(tmp_path / "marking.db")
    saved = store.create(_operation(), path)

    assert saved.id
    assert store.get(saved.id, path).status is OperationStatus.DRAFT


def test_sent_operation_cannot_be_deleted(tmp_path):
    """Запись — единственное свидетельство, что документ в ГИС МТ существует."""
    path = str(tmp_path / "marking.db")
    saved = store.create(_operation(), path)
    saved.status = OperationStatus.SENT
    store.update(saved, path)

    with pytest.raises(ValueError, match="удалить нельзя"):
        store.delete(saved.id, path)


def test_failed_operation_can_be_deleted(tmp_path):
    path = str(tmp_path / "marking.db")
    saved = store.create(_operation(), path)
    saved.status = OperationStatus.FAILED
    store.update(saved, path)

    store.delete(saved.id, path)

    assert store.get(saved.id, path) is None


def test_sending_is_not_resendable():
    """Обрыв на отправке не значит, что сервер её не принял."""
    assert not OperationStatus.SENDING.resendable
    assert not OperationStatus.SENT.resendable
    assert OperationStatus.FAILED.resendable
    assert OperationStatus.DRAFT.resendable


def test_unknown_status_is_treated_as_pending(tmp_path):
    """Неизвестное состояние безопаснее считать незавершённым."""
    path = str(tmp_path / "marking.db")
    saved = store.create(_operation(), path)
    with store.connect(path) as connection:
        connection.execute("UPDATE operation SET status = 'выдумка' WHERE id = ?",
                           (saved.id,))
        connection.commit()

    assert store.get(saved.id, path).status is OperationStatus.SENT


def test_same_codes_are_noticed_as_a_repeat(tmp_path):
    """Второй запуск того же набора — почти всегда второе нажатие."""
    path = str(tmp_path / "marking.db")
    first = store.create(_operation(), path)
    first.status = OperationStatus.SENT
    store.update(first, path)

    found = store.duplicates(["код-2", "код-1"], OperationKind.WITHDRAWAL, path)

    assert [item.id for item in found] == [first.id]


def test_repeat_check_ignores_order_and_kind(tmp_path):
    path = str(tmp_path / "marking.db")
    saved = store.create(_operation(), path)
    saved.status = OperationStatus.SENT
    store.update(saved, path)

    assert not store.duplicates(["код-1", "код-2"], OperationKind.SHIP, path)
    assert not store.duplicates(["код-3"], OperationKind.WITHDRAWAL, path)


def test_check_is_recorded_as_a_finished_operation(tmp_path):
    """Проверка ничего не меняет в ГИС МТ — ждать по ней ответа нечего."""
    path = str(tmp_path / "marking.db")

    saved = service.record_check(["код-1", "код-2"], contour=Contour.SANDBOX,
                                 db_path=path)

    assert saved.status is OperationStatus.DONE
    assert saved.checked_at is not None
    assert store.get(saved.id, path).kind is OperationKind.CHECK
    assert not store.pending(path), "закрытая проверка не должна ждать опроса"


def test_fingerprint_ignores_order_and_duplicates():
    assert fingerprint(["b", "a"]) == fingerprint(["a", "b", "a"])
    assert fingerprint(["a"]) != fingerprint(["b"])


def test_pending_operations_are_listed_for_polling(tmp_path):
    path = str(tmp_path / "marking.db")
    waiting = store.create(_operation(codes=["к-1"]), path)
    waiting.status = OperationStatus.SENT
    store.update(waiting, path)
    finished = store.create(_operation(codes=["к-2"]), path)
    finished.status = OperationStatus.DONE
    store.update(finished, path)

    assert [item.id for item in store.pending(path)] == [waiting.id]


def test_polling_does_nothing_when_disabled(tmp_path, monkeypatch):
    """Если опрос отключили, судьба операции не угадывается."""
    monkeypatch.setattr(service, "STATUS_POLLING_READY", False)
    path = str(tmp_path / "marking.db")
    saved = store.create(_operation(), path)
    saved.status = OperationStatus.SENT
    store.update(saved, path)

    assert service.refresh_pending(path) == []
    assert store.get(saved.id, path).status is OperationStatus.SENT


# --- проверка кодов ----------------------------------------------------------------

def test_codes_are_split_into_batches(monkeypatch, tmp_path):
    """Тысяча кодов на запрос — потолок, проверенный ответом сервера."""
    sent: list[list[str]] = []

    def ask(batch, contour):
        sent.append(list(batch))
        return [_fake_info(code) for code in batch]

    monkeypatch.setattr(service, "_ask", ask)
    codes = [f"код-{n}" for n in range(BATCH_SIZE * 2 + 20)]

    service.check(codes, contour=Contour.SANDBOX, use_cache=False,
                  db_path=str(tmp_path / "m.db"))

    assert [len(part) for part in sent] == [BATCH_SIZE, BATCH_SIZE, 20]


def _fake_info(code: str):
    from app.core.marking.models import CodeInfo

    return CodeInfo(code=code, found=True, valid=True, state=CodeState.INTRODUCED)


def test_missing_code_in_the_answer_is_not_treated_as_fine():
    """Код ушёл в запрос, а в ответе его нет — это повод насторожиться."""
    result = service._parse_check({"codes": []}, ["код-1"])

    assert len(result) == 1
    assert not result[0].found
    assert result[0].problems


def test_answer_shape_may_be_a_list_or_an_object():
    as_list = service._parse_check([{"cis": "к", "status": "INTRODUCED"}], ["к"])
    as_object = service._parse_check(
        {"codes": [{"cis": "к", "status": "INTRODUCED"}]}, ["к"])

    assert as_list[0].state is CodeState.INTRODUCED
    assert as_object[0].state is CodeState.INTRODUCED


def test_unknown_state_does_not_break_the_answer():
    """Система добавляет состояния — приложение обязано это переживать."""
    assert parse_state("НЕЧТО_НОВОЕ") is CodeState.UNKNOWN
    assert parse_state("INTRODUCED") is CodeState.INTRODUCED
    assert parse_state("in_circulation") is CodeState.INTRODUCED


def test_check_results_are_remembered(tmp_path):
    path = str(tmp_path / "marking.db")
    from app.core.marking.models import CodeInfo

    store.remember_checks(
        [CodeInfo(code="к-1", gtin="0" * 14, state=CodeState.INTRODUCED,
                  valid=True, found=True)], Contour.SANDBOX, path)

    known = store.known_checks(["к-1"], Contour.SANDBOX, path)

    assert known["к-1"].state is CodeState.INTRODUCED


def test_cache_does_not_mix_contours(tmp_path):
    """Один код в песочнице и в бою — разные вещи."""
    path = str(tmp_path / "marking.db")
    from app.core.marking.models import CodeInfo

    store.remember_checks([CodeInfo(code="к-1", found=True)], Contour.SANDBOX, path)

    assert store.known_checks(["к-1"], Contour.PRODUCTION, path) == {}


def test_crypto_tail_is_stripped_before_asking(monkeypatch, tmp_path):
    """Система ждёт код идентификации: с подписью тот же код получает отказ.

    Проверено живым кодом с пачки духов: полный код отвечал ошибкой, он же без
    ключа и значения проверки — сведениями.
    """
    sent: list[list[str]] = []
    monkeypatch.setattr(service, "_ask", lambda batch, contour: (
        sent.append(list(batch)) or [_fake_info(code) for code in batch]))
    scanned = ("0103770014214423215Xtj9=4WZnWPI91EE1192"
               "9xCxykVs/R8ooelKq+ZgCjs63ysRsnNs2MEKJDa98zs=")

    service.check([scanned], contour=Contour.SANDBOX, use_cache=False,
                  db_path=str(tmp_path / "m.db"))

    assert sent == [["0103770014214423215Xtj9=4WZnWPI"]]


def test_the_same_item_scanned_and_pasted_is_one_code(monkeypatch, tmp_path):
    """Со сканера код приходит с хвостом, из таблицы — без: экземпляр один."""
    sent: list[list[str]] = []
    monkeypatch.setattr(service, "_ask", lambda batch, contour: (
        sent.append(list(batch)) or [_fake_info(code) for code in batch]))
    scanned = ("0103770014214423215Xtj9=4WZnWPI91EE1192"
               "9xCxykVs/R8ooelKq+ZgCjs63ysRsnNs2MEKJDa98zs=")

    result = service.check([scanned, "0103770014214423215Xtj9=4WZnWPI"],
                           contour=Contour.SANDBOX, use_cache=False,
                           db_path=str(tmp_path / "m.db"))

    assert sent == [["0103770014214423215Xtj9=4WZnWPI"]]
    assert len(result) == 1


def test_scanner_noise_is_stripped_before_asking():
    """Сканер добавляет признак символики — в запрос он уйти не должен."""
    prepared = service._prepare(["]d2010460123456789021ABC", "]d2010460123456789021ABC"])

    assert len(prepared) == 1
    assert not prepared[0].startswith("]d2")


# --- модель операции ------------------------------------------------------------------

def test_withdrawal_is_marked_irreversible():
    assert not OperationKind.WITHDRAWAL.reversible
    assert not OperationKind.REMARK.reversible
    assert OperationKind.CHECK.reversible
    assert OperationKind.CHECK.read_only


def test_danger_is_about_production_only():
    """В песочнице подтверждение не нужно — там ошибка ничего не стоит."""
    live = Operation(kind=OperationKind.WITHDRAWAL, contour=Contour.PRODUCTION)
    test = Operation(kind=OperationKind.WITHDRAWAL, contour=Contour.SANDBOX)

    assert live.dangerous
    assert not test.dangerous


def test_batch_count_matches_the_limit():
    operation = Operation(codes=[f"к-{n}" for n in range(BATCH_SIZE * 2 + 1)])

    assert operation.batches == 3


def test_product_group_is_data_not_a_constant():
    assert group_of("perfumery").title == "Духи и туалетная вода"
    assert group_of("выдумка") is None


# --- то, что выяснено обращением к живому API ------------------------------------

def test_signature_is_attached():
    """Отсоединённую подпись система маркировки не принимает.

    Проверено на обоих контурах: с `detached=True` ответ «Подпись невалидна.
    Код ошибки: 2» при любых прочих параметрах, с присоединённой — токен.
    Значение вынесено константой, чтобы правка не прошла незамеченной.
    """
    from app.core.marking import crypto

    assert crypto._ATTACHED is False


def test_not_found_answer_is_a_result_not_an_error():
    """У сведений о кодах ненайденный код делает ответ целиком 404.

    Тело при этом полноценное, и «часть кодов не найдена» — это и есть
    полезный результат проверки.
    """
    assert 404 in service.CHECK_TOLERATE


def test_check_body_is_a_bare_list(monkeypatch):
    """На объект сервер отвечает «Cannot deserialize value of type ArrayList»."""
    sent = {}

    def post(system, path, **kwargs):
        sent.update(path=path, body=kwargs.get("body"),
                    tolerate=kwargs.get("tolerate"))
        return []

    monkeypatch.setattr(service.transport, "post", post)
    monkeypatch.setattr(service.session, "authorized", lambda call: call("т"))

    service._ask(["к-1", "к-2"], Contour.PRODUCTION)

    assert sent["path"] == "/cises/info"
    assert sent["body"] == ["к-1", "к-2"]
    assert 404 in sent["tolerate"]


def test_answer_puts_details_inside_cis_info():
    """Сведения лежат вложенным объектом, а причина отказа — рядом с ним."""
    result = service._parse_check([{
        "cisInfo": {"requestedCis": "к-1", "cis": "к-1", "gtin": "",
                    "productGroup": None},
        "errorMessage": "КМ/КИ не найден",
        "errorCode": "404",
    }], ["к-1"])

    assert len(result) == 1
    assert not result[0].found
    assert "не найден" in result[0].problems[0]


# --- разрешительная документация (РД) ---------------------------------------------

def _answer(**cis_info):
    """Одна запись ответа `cises/info` по найденному коду в обороте."""
    return [{"cisInfo": {"requestedCis": "к-1", "cis": "к-1", "gtin": "0" * 14,
                         "status": "INTRODUCED", **cis_info}}]


def _doc(group, number="ЕАЭС N RU Д-FR.РА01.В.00001/25"):
    return {"type": "CONFORMITY_DECLARATION", "number": number,
            "date": "2025-01-01T00:00:00.000Z", "indx": 1, "statusGroup": group}


def test_code_without_cert_doc_has_no_permit():
    """Так 1С видит «Некорректный статус РД — статус неизвестен».

    Случай из жизни: УПД на духи, 18 кодов одной партии импортёра без `certDoc`,
    хотя код в обороте. ГИС МТ не присылает массив вовсе, если РД нет.
    """
    item = service._parse_check(_answer(), ["к-1"])[0]

    assert item.state is CodeState.INTRODUCED
    assert item.permits == []
    assert item.permit_state is PermitState.MISSING
    assert item.permit_state.troubled


def test_valid_declaration_is_fine():
    item = service._parse_check(_answer(certDoc=[_doc(1)]), ["к-1"])[0]

    assert item.permit_state is PermitState.VALID
    assert not item.permit_state.troubled
    assert item.permits[0].number.endswith("00001/25")


@pytest.mark.parametrize("package", [
    {"packageType": "SET"},
    {"cisType": "PRODUCT_SET"},
    {"packType": "LEVEL1"},
    {"packageType": "UNIT", "generalPackageType": "SET"},
])
def test_set_requires_checking_permits_of_its_contents(package, tmp_path):
    item = service._parse_check(_answer(**package), ["к-1"])[0]
    db_path = str(tmp_path / "marking.sqlite")
    store.remember_checks([item], Contour.SANDBOX, db_path)
    cached = store.known_checks([item.code], Contour.SANDBOX, db_path)[item.code]

    for result in (item, cached):
        assert result.permit_state is PermitState.SET_CONTENTS
        assert not result.permit_state.troubled
        assert not result.remarks


def test_code_is_judged_by_its_best_document():
    """У кода бывает десяток деклараций, и одной истёкшей среди них мало."""
    item = service._parse_check(
        _answer(certDoc=[_doc(11), _doc(1, "другой")]), ["к-1"])[0]

    assert item.permit_state is PermitState.VALID


@pytest.mark.parametrize("group, expected", [
    (1, PermitState.VALID),
    (4, PermitState.UNCONFIRMED),      # «неизвестный статус» — ГИС МТ пропустит
    (27, PermitState.UNCONFIRMED),     # аварийный режим
    (2, PermitState.LAPSED),           # приостановлен
    (11, PermitState.LAPSED),          # истёк срок
    (7, PermitState.LAPSED),           # не найден в реестре РА
    (3, PermitState.INVALID),
    (18, PermitState.INVALID),
    (99, PermitState.LAPSED),          # новая группа должна насторожить
])
def test_status_groups_follow_the_true_api_reference(group, expected):
    assert PermitDoc(status_group=group).state is expected


@pytest.mark.parametrize("group, words", [
    (2, "приостановлен"),
    (7, "не найден в реестре"),
    (11, "истёк"),
])
def test_yellow_group_names_its_reason(group, words):
    """«Истёк» про документ, который действует, но вписан в код с чужой датой,
    отправляет поставщика не туда: группа 7 — это несовпадение с реестром."""
    item = service._parse_check(_answer(certDoc=[_doc(group)]), ["к-1"])[0]

    assert words in item.remarks[-1]
    assert words in item.permits[0].title


def test_unknown_yellow_group_is_shown_with_its_number():
    item = service._parse_check(_answer(certDoc=[_doc(99)]), ["к-1"])[0]

    assert item.permit_state is PermitState.LAPSED
    assert "группа 99" in item.permits[0].title
    assert item.remarks[-1] == PermitState.LAPSED.remark


def test_status_group_may_come_as_a_colour_or_a_string():
    assert PermitDoc(color="green").state is PermitState.VALID
    assert PermitDoc(color="Red").state is PermitState.INVALID
    item = service._parse_check(_answer(certDoc=[_doc("3")]), ["к-1"])[0]
    assert item.permit_state is PermitState.INVALID


def test_reason_from_the_card_means_no_permit_is_needed():
    item = service._parse_check(_answer(certDocRequirementDetails={
        "notRequiredReason": "не подлежит", "isRequired": True}), ["к-1"])[0]

    assert item.permit_state is PermitState.EXEMPT
    assert not item.permit_state.troubled


def test_not_found_code_says_nothing_about_permits():
    """Про ненайденный код РД неизвестен — это не «РД нет»."""
    item = service._parse_check([{
        "cisInfo": {"requestedCis": "к-1"},
        "errorMessage": "КМ/КИ не найден", "errorCode": "404"}], ["к-1"])[0]

    assert item.permit_state is PermitState.UNKNOWN
    assert not item.permit_state.troubled


def test_permits_survive_the_cache(tmp_path):
    path = str(tmp_path / "marking.db")
    item = service._parse_check(_answer(certDoc=[_doc(11)]), ["к-1"])[0]
    bare = service._parse_check(_answer(), ["к-1"])[0]
    bare.code = "к-2"

    store.remember_checks([item, bare], Contour.SANDBOX, path)
    known = store.known_checks(["к-1", "к-2"], Contour.SANDBOX, path)

    assert known["к-1"].permits[0].status_group == 11
    assert known["к-1"].permit_state is PermitState.LAPSED
    assert known["к-2"].permit_state is PermitState.MISSING


def test_old_cache_is_upgraded_without_turning_red(tmp_path):
    """Ответы, сохранённые до разбора РД, — «не спрашивали», а не «нет РД»."""
    import sqlite3

    from app.core.marking import schema

    path = str(tmp_path / "marking.db")
    with sqlite3.connect(path) as connection:
        schema._step_1(connection)
        connection.execute("PRAGMA user_version = 1")
        connection.execute(
            "INSERT INTO code_check (code, state, found, contour, checked_at)"
            " VALUES ('к-1', 'introduced', 1, 'sandbox', '2026-10-01T00:00:00')")
    connection.close()

    known = store.known_checks(["к-1"], Contour.SANDBOX, path)

    assert known["к-1"].permit_state is PermitState.UNKNOWN


def test_cached_answer_without_permits_is_asked_again(monkeypatch, tmp_path):
    """Иначе после обновления колонка «РД» пустовала бы до ручной перепроверки."""
    path = str(tmp_path / "marking.db")
    from app.core.marking.models import CodeInfo

    store.remember_checks(
        [CodeInfo(code="0104600000000001215AAAAAAAAAAAA", found=True,
                  state=CodeState.INTRODUCED),
         CodeInfo(code="0104600000000001215BBBBBBBBBBBB", found=True,
                  state=CodeState.INTRODUCED, permits=[])],
        Contour.SANDBOX, path)
    sent: list[list[str]] = []
    monkeypatch.setattr(service, "_ask", lambda batch, contour: (
        sent.append(list(batch)) or [_fake_info(code) for code in batch]))

    service.check(["0104600000000001215AAAAAAAAAAAA",
                   "0104600000000001215BBBBBBBBBBBB"],
                  contour=Contour.SANDBOX, db_path=path)

    assert sent == [["0104600000000001215AAAAAAAAAAAA"]]


def test_permit_remark_joins_the_problems():
    """Замечание о РД выводится из сохранённых сведений, а не из ответа."""
    from app.core.marking.models import CodeInfo

    item = CodeInfo(code="к-1", found=True, permits=[], problems=["ответ системы"])

    assert item.remarks == ["ответ системы",
                            "нет разрешительного документа (РД) — 1С не примет"]
    assert CodeInfo(code="к-2", found=True).remarks == []


def test_export_refuses_an_empty_list(tmp_path):
    from app.core.marking import check_export

    with pytest.raises(ValueError):
        check_export.save([], str(tmp_path / "пусто.xlsx"))
