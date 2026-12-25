import importlib
import io
import json
from contextlib import contextmanager
from urllib.error import HTTPError

from test_payments_loading import application
from test_server_migrations import load_api

from app.core.payments import transport
from app.ui.widgets.payments_game import OrderGame
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest


def test_only_admin_can_toggle_and_payment_routes_resume(load_api, monkeypatch):
    main, client = load_api("postgresql://test:test@localhost/test")
    security = importlib.import_module(main.__package__ + ".security")
    user = security.User(1, "manager", "Manager", False, frozenset())
    main.app.dependency_overrides[security.current_user] = lambda: user
    enabled = False
    audit = []

    class Cursor:
        rowcount = 0

        def execute(self, query, params):
            nonlocal enabled
            if query.startswith("UPDATE payments_maintenance"):
                self.rowcount = int(enabled != params[0])
                enabled = params[0]
            else:
                assert query.startswith("INSERT INTO audit_log")
                audit.append(params)

    @contextmanager
    def cursor():
        yield Cursor()

    def fetch_one(query, params=None):
        if query == "SELECT enabled FROM payments_maintenance":
            return {"enabled": enabled}
        assert query == "SELECT COUNT(*) AS payments FROM payment"
        return {"payments": 0}

    monkeypatch.setattr(main.db, "cursor", cursor)
    monkeypatch.setattr(main.db, "fetch_one", fetch_one)
    monkeypatch.setattr(main.db, "fetch_all", lambda query: [])
    endpoint = "/api/maintenance/payments"
    assert client.get(endpoint).status_code == 403
    assert client.put(endpoint, json={"enabled": True}).status_code == 403

    user = security.User(2, "admin", "Admin", True, frozenset())
    assert client.get(endpoint).json() == {"enabled": False}
    for _ in range(2):
        assert client.put(endpoint, json={"enabled": True}).json() == {"enabled": True}
    for method, path in (("GET", "/api/payments"), ("GET", "/api/payments/changes/head"),
                         ("GET", "/api/budgets"), ("GET", "/api/imports/last"),
                         ("GET", "/api/payments/1/files"), ("GET", "/api/recipients/links"),
                         ("POST", "/api/sync/upload")):
        response = client.request(method, path)
        assert response.status_code == 503
        error = HTTPError(path, 503, "", response.headers, io.BytesIO(response.content))
        assert isinstance(transport._failure(error), transport.PaymentsMaintenance)
    assert client.get("/api/health").status_code == 200
    assert client.put(endpoint, json={"enabled": False}).json() == {"enabled": False}
    assert client.get("/api/budgets").json() == []
    assert [json.loads(changes) for _, changes in audit] == [{"enabled": True}, {"enabled": False}]


def test_arcade_can_be_played_restarted_and_paused(application):
    game = OrderGame()
    game.resize(620, 420)
    game.show()
    board = game.board
    assert "техработы" in game.title.text()
    assert game.title.isVisible() and game.play.isVisible()
    assert not board.isVisible() and not board._timer.isActive()
    game.play.click()
    assert game.title.isVisible() and board.isVisible()
    assert len(board._sprites) == 6 and all(not sprite.isNull() for sprite in board._sprites)
    QTest.keyClick(board, Qt.Key.Key_Left)
    assert board._basket < 0.5
    for product in board._order.copy():
        board._catch(product)
    assert board._orders == 1 and board._combo == 3 and board._score == 61
    extra = next(kind for kind in range(6) if kind not in board._order)
    board._catch(extra)
    assert board._remaining <= 43 and board._combo == 0
    board._remaining = 0
    board._tick()
    assert game.start.text() == "Играть ещё"
    game.start.click()
    assert board._score == 0 and board._best == 61
    game.reset()
    assert game.play.isVisible() and not board.isVisible()
    assert not board._timer.isActive()
    game.close()
