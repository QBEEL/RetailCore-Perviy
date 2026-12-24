"""Частичное изъятие из КИТУ с подменой ЧЗ и УКЭП."""
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.core.marking import introduce, reaggregation, service, store, transport
from app.core.marking.models import CodeInfo, CodeState, Contour, OperationKind, OperationStatus

BOX = "TEST-BOX-01"
ITEM = "010460700123001421REMOVEME"
LEFT = "010460700123001421LEAVEME"
INN = "7701234567"
CONTOUR = Contour.SANDBOX


@pytest.fixture
def fresh(monkeypatch):
    session = SimpleNamespace(contour=CONTOUR, inn=INN, thumbprint="test", owner="test")
    monkeypatch.setattr(service, "signed_in", lambda: True)
    monkeypatch.setattr(service, "current", lambda: session)
    box = CodeInfo(
        code=BOX, found=True, valid=True, owner_inn=INN, product_group="chemistry",
        package_type="BOX", state=CodeState.INTRODUCED, children=(ITEM, LEFT),
    )
    item = replace(box, code=ITEM, package_type="UNIT", children=(), raw={"cisInfo": {"parent": BOX}})
    answers = {BOX: box, ITEM: item, LEFT: replace(item, code=LEFT)}
    monkeypatch.setattr(service, "check_exact", lambda codes, _: [answers[code] for code in codes])
    return answers


def test_removal_document_and_journal(fresh, monkeypatch):
    calls = []

    def submit(document, thumbprint, group, contour, *, on_created, wait):
        calls.append((json.loads(document.render()), document.wire_type(group), group))
        on_created("test-document")
        waiting, = store.pending()
        assert service.can_refresh(waiting)
        assert waiting.document_id == "test-document"
        return introduce.Sent("test-document", introduce.DocStatus("CHECKED_OK"))

    monkeypatch.setattr(introduce, "send", submit)
    operation = reaggregation.send(BOX, (ITEM,), INN, "test", CONTOUR)
    assert operation.status is OperationStatus.DONE
    assert store.get(operation.id).status is OperationStatus.DONE
    assert calls == [({
        "participant_inn": INN, "reaggregation_type": "REMOVING", "uitu": BOX,
        "uit_uitu_list": [{"uit_uitu": ITEM}],
    }, "REAGGREGATION_DOCUMENT", "chemistry")]


def test_pending_removal_blocks_another_request_for_same_package(fresh, monkeypatch):
    calls = []

    def submit(document, *_args, **_kwargs):
        calls.append(document.codes)
        raise introduce.IntroduceUnknown("Ответ не получен")

    monkeypatch.setattr(introduce, "send", submit)
    operation = reaggregation.send(BOX, (ITEM,), INN, "test", CONTOUR)
    assert operation.status is OperationStatus.SENDING
    with pytest.raises(ValueError, match="уже есть незавершённое изъятие"):
        reaggregation.send(BOX, (LEFT,), INN, "test", CONTOUR)
    assert calls == [(ITEM,)]


@pytest.mark.parametrize("change, message", [
    ({"owner_inn": "1111111111"}, "принадлежит вашей организации"),
    ({"package_type": "GROUP"}, "транспортной упаковки"),
    ({"children": (ITEM,)}, "расформирует упаковку"),
    ({"children": (LEFT,)}, "в составе упаковки"),
])
def test_parent_must_be_eligible(fresh, change, message):
    fresh[BOX] = replace(fresh[BOX], **change)
    with pytest.raises(ValueError, match=message):
        reaggregation.prepare(BOX, (ITEM,), INN, CONTOUR)


def test_rechecks_exact_parent_and_code_membership(fresh, monkeypatch):
    calls = []
    fresh[ITEM].raw["cisInfo"]["parent"] = "OTHER"

    def ask(codes, _):
        calls.append(tuple(codes))
        return [fresh[code] for code in codes]

    monkeypatch.setattr(service, "check_exact", ask)
    with pytest.raises(ValueError, match="не подтвердил привязку"):
        reaggregation.prepare(BOX, (ITEM,), INN, CONTOUR)
    assert calls == [(BOX, ITEM)]


def test_check_exact_sends_parent_without_normalizing(monkeypatch):
    raw_parent = "010460700123001413260724210000117"
    asked = []
    monkeypatch.setattr(service, "_ask", lambda batch, _: asked.extend(batch) or [])
    service.check_exact((raw_parent,), CONTOUR)
    assert asked == [raw_parent]


def test_locate_uses_current_parent_and_ignores_a_previous_link(fresh):
    fresh[BOX] = replace(fresh[BOX], package_type="SET", product_name="Тестовый набор")
    result = reaggregation.locate((ITEM,), INN, "test", CONTOUR)
    assert result.linked == {BOX: [ITEM]}
    assert result.packages[BOX].children == (ITEM, LEFT)
    assert result.contents == {code: fresh[code] for code in (ITEM, LEFT)}
    assert not result.unconfirmed

    fresh[ITEM] = replace(fresh[ITEM], raw={})
    assert reaggregation.locate((ITEM,), INN, "test", CONTOUR) == reaggregation.PackageLocation(
        {}, {}, {}, ())


def test_locate_keeps_verified_composition_when_contents_lookup_fails(fresh, monkeypatch):
    def ask(codes, contour):
        assert contour is CONTOUR
        if LEFT in codes:
            raise transport.Offline("Нет связи с ЧЗ")
        return [fresh[code] for code in codes]

    monkeypatch.setattr(service, "check_exact", ask)
    result = reaggregation.locate((ITEM,), INN, "test", CONTOUR)

    assert result.linked == {BOX: [ITEM]}
    assert result.packages[BOX].children == (ITEM, LEFT)
    assert result.contents == {ITEM: fresh[ITEM]}
    assert result.contents_error == "Нет связи с ЧЗ"


def test_disband_is_signed_once_and_pending_status_is_refreshed(fresh, monkeypatch):
    parent = replace(fresh[BOX], package_type="SET")
    fresh[BOX] = parent
    submissions = []

    def submit(document, thumbprint, group, contour, *, on_created, wait):
        submissions.append((json.loads(document.render()), document.wire_type(group), thumbprint, contour))
        on_created("test-disband")
        return introduce.Sent("test-disband", introduce.DocStatus("IN_PROGRESS"))

    monkeypatch.setattr(introduce, "send", submit)
    operation = reaggregation.disband(BOX, (ITEM,), parent, INN, "test", CONTOUR)
    assert operation.kind is OperationKind.DISAGGREGATION
    assert operation.status is OperationStatus.SENT
    assert service.can_refresh(operation)
    with pytest.raises(ValueError, match="незавершённое расформирование"):
        reaggregation.disband(BOX, (LEFT,), parent, INN, "test", CONTOUR)
    assert submissions == [({"participant_inn": INN, "products_list": [{"uitu": BOX}]},
                            "DISAGGREGATION_DOCUMENT", "test", CONTOUR)]

    polled = []

    def status(doc_id, group, contour):
        polled.append((doc_id, group, contour))
        return introduce.DocStatus("CHECKED_OK")

    monkeypatch.setattr(introduce, "status", status)
    updated, = service.refresh_pending()
    assert updated.status is OperationStatus.DONE
    assert polled == [("test-disband", "chemistry", CONTOUR)]
    assert len(submissions) == 1


@pytest.mark.parametrize("change, message", [
    ({"owner_inn": "1111111111"}, "принадлежит вашей организации"),
    ({"state": CodeState.DISAGGREGATED}, "уже расформирован"),
    ({"package_type": "LEVEL1"}, "относится к набору"),
    ({"children": (ITEM,)}, "Состав или товарная группа набора изменились"),
    ({"raw": {"cisInfo": {"parent": "TEST-OUTER"}}}, "вложен в другую упаковку"),
])
def test_disband_rejects_an_ineligible_or_changed_parent(fresh, change, message):
    parent = replace(fresh[BOX], package_type="SET")
    fresh[BOX] = replace(parent, **change)
    with pytest.raises(ValueError, match=message):
        reaggregation.disband(BOX, (ITEM,), parent, INN, "test", CONTOUR)
    assert not store.pending()


def test_disband_many_rechecks_each_set_and_keeps_partial_results(fresh, monkeypatch):
    first = replace(fresh[BOX], package_type="SET")
    changed = replace(first, code="TEST-CHANGED")
    last = replace(first, code="TEST-LAST", product_group="cosmetics")
    foreign = replace(first, code="TEST-FOREIGN", owner_inn="1111111111")
    fresh.update((info.code, info) for info in (first, changed, last, foreign))
    ready, skipped = reaggregation.prepare_disband_many(
        (first.code, first.code, changed.code, foreign.code, last.code), INN, "test", CONTOUR,
    )
    assert ready == [first, changed, last]
    assert "принадлежит вашей организации" in skipped[foreign.code]
    fresh[changed.code] = replace(changed, children=(LEFT,))
    sent = []
    progress = []

    def submit(document, thumbprint, group, contour, *, on_created, wait):
        assert wait == 0
        sent.append((document.package, group))
        on_created(document.package)
        status = "CHECKED_OK" if document.package == first.code else "IN_PROGRESS"
        return introduce.Sent(document.package, introduce.DocStatus(status))

    monkeypatch.setattr(introduce, "send", submit)
    operations, errors = reaggregation.disband_many(
        ready, INN, "test", CONTOUR, progress=lambda done, total: progress.append((done, total)),
    )
    assert sent == [(first.code, "chemistry"), (last.code, "cosmetics")]
    assert "Состав или товарная группа" in errors[changed.code]
    assert [operation.status for operation in operations] == [
        OperationStatus.DONE, OperationStatus.SENT,
    ]
    assert [operation.reason for operation in store.pending()] == [last.code]
    assert progress == [(1, 3), (2, 3), (3, 3)]


def test_disband_rejects_a_changed_member_link(fresh):
    parent = replace(fresh[BOX], package_type="LEVEL1", raw={"cisInfo": {"generalPackageType": "SET"}})
    fresh[BOX] = parent
    fresh[ITEM] = replace(fresh[ITEM], raw={"cisInfo": {"parent": "TEST-OTHER"}})
    with pytest.raises(ValueError, match="Привязка проверяемого кода изменилась"):
        reaggregation.disband(BOX, (ITEM,), parent, INN, "test", CONTOUR)
    assert not store.pending()
