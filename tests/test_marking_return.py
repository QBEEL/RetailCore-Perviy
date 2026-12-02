"""Возврат в оборот с подменой True API и подписи."""
import base64
import json
from dataclasses import replace

import pytest

from app.core.marking import introduce, return_to_circulation as returns, service, session, store
from app.core.marking.models import Contour, OperationKind, OperationStatus

INN = "1234567890"
CERT = "test-certificate"
CONTOUR = Contour.SANDBOX
FIRST, SECOND, THIRD = ("010465013903196121TEST0000000" + str(i) for i in range(1, 4))


def row(code, status="RETIRED", reason="USE_OWN", group="cosmetics", owner=INN, extra="EMPTY"):
    return {"cisInfo": {
        "requestedCis": code, "status": status, "statusEx": extra,
        "withdrawReason": reason, "productGroup": group, "ownerInn": owner,
    }}


@pytest.fixture
def online(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(session, "session", session.Session(
        contour=CONTOUR, inn=INN, token="test-token", thumbprint=CERT))
    monkeypatch.setattr(session, "authorized", lambda request: request("test-token"))


def test_prepare_excludes_circulating_and_foreign_codes_and_splits_groups(online, monkeypatch):
    codes = FIRST, SECOND, THIRD, "foreign", "other-reason", "special"
    response = [
        row(FIRST), row(SECOND, status="INTRODUCED"), row(THIRD, reason="OWN_USE", group="lp"),
        row("foreign", owner="0123456789"), row("other-reason", reason="LOSS"),
        row("special", extra="WAIT_TRANSFER_TO_OWNER"),
    ]
    monkeypatch.setattr(service, "_ask", lambda batch, contour: service._parse_check(response, batch))

    documents, circulating = returns.prepare(codes, INN, CERT, CONTOUR)

    assert circulating == 1
    assert [(doc.group, doc.codes) for doc in documents] == [
        ("cosmetics", (FIRST,)), ("lp", (THIRD,)),
    ]
    assert all(doc.reason == "OWN_USE_RETURN" for doc in documents)
    with pytest.raises(introduce.IntroduceProblem, match="причину возврата"):
        replace(documents[0], reason="").render()


def test_submit_filters_current_status_and_signs_return_payload(online, monkeypatch):
    monkeypatch.setattr(service, "_ask", lambda batch, contour: service._parse_check(
        [row(FIRST), row(SECOND, status="INTRODUCED")], batch))
    signed = []
    monkeypatch.setattr(introduce.crypto, "sign",
                        lambda text, cert, detached: signed.append((text, cert, detached)) or "sign")
    requests = []

    def post(api, path, **kwargs):
        requests.append((api, path, kwargs))
        return "doc-1"

    monkeypatch.setattr(introduce.transport, "post", post)
    monkeypatch.setattr(introduce, "status", lambda *args: introduce.DocStatus("CHECKED_OK"))
    document = returns.Document(INN, "cosmetics", (FIRST, SECOND), returns.REASON)

    operations, skipped = returns.send([document], CERT, CONTOUR)

    assert skipped == 1
    [(api, path, request)] = requests
    assert (api, path, request["params"]) == ("trueapi", introduce.CREATE_PATH, {"pg": "cosmetics"})
    assert request["contour"] is CONTOUR
    body = request["body"]
    assert body["type"] == "LP_RETURN"
    assert body["document_format"] == "MANUAL"
    assert body["signature"] == "sign"
    text = base64.b64decode(body["product_document"]).decode()
    assert signed == [(text, CERT, True)]
    assert json.loads(text) == {
        "trade_participant_inn": INN, "return_type": "OWN_USE_RETURN",
        "products_list": [{"ki": FIRST}],
    }
    [operation] = operations
    saved = store.get(operation.id)
    assert (saved.kind, saved.status) == (OperationKind.RETURN, OperationStatus.DONE)
    assert saved.document_id == "doc-1"
    assert saved.codes == [FIRST]
    assert saved.reason == "OWN_USE_RETURN"


def test_uncertain_submission_blocks_overlapping_return(online, monkeypatch):
    monkeypatch.setattr(service, "_ask", lambda batch, contour: service._parse_check(
        [row(code) for code in batch], batch))
    calls = []

    def unknown(*args, **kwargs):
        calls.append(args)
        raise introduce.IntroduceUnknown("Исход отправки неизвестен")

    monkeypatch.setattr(introduce, "send", unknown)
    document = returns.Document(INN, "cosmetics", (FIRST,), returns.REASON)
    [operation], _ = returns.send([document], CERT, CONTOUR)

    assert operation.status is OperationStatus.SENT
    with pytest.raises(ValueError, match="незавершённый возврат"):
        returns.send([replace(document, codes=(SECOND, FIRST))], CERT, CONTOUR)
    assert len(calls) == 1


def test_refresh_retired_cache_from_previous_version(online, monkeypatch):
    [old] = service._parse_check([row(FIRST)], (FIRST,))
    store.remember_checks([replace(old, withdraw_reason=None)], CONTOUR)
    calls = []

    def ask(batch, contour):
        calls.append(tuple(batch))
        return service._parse_check([row(FIRST)], batch)

    monkeypatch.setattr(service, "_ask", ask)
    assert service.check([FIRST], contour=CONTOUR)[0].withdraw_reason == "USE_OWN"
    assert service.check([FIRST], contour=CONTOUR)[0].withdraw_reason == "USE_OWN"
    assert calls == [(FIRST,)]
