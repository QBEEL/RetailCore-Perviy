"""Точка входа API оплат RetailCore."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI

from . import db, migrations
from .version import API_VERSION
from .routers import (
    ai,
    audit,
    auth,
    budgets,
    claim_brands,
    claims,
    covers,
    dds,
    disband,
    files,
    imports,
    maintenance,
    payments,
    payment_changes,
    recipients,
    reports,
    suppliers,
    sync,
    torg,
    users,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Пул открывается при старте, а не при первом запросе: так неверный пароль
    # к базе виден сразу в журнале контейнера, а не через час работы.
    try:
        db.pool.open(wait=True, timeout=30)
        with db.cursor() as cursor:
            migrations.check_current(cursor)
        yield
    finally:
        db.pool.close()


app = FastAPI(
    title="RetailCore — оплаты",
    description="Общая база оплат поставщикам для категорийных менеджеров.",
    version=API_VERSION,
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(ai.router)
app.include_router(audit.router)
for payment_router in (payment_changes.router, payments.router, files.router,
                       budgets.router, imports.router, recipients.router, sync.router):
    app.include_router(payment_router, dependencies=[Depends(maintenance.payments_available)])
app.include_router(claims.router)
app.include_router(claim_brands.router)
app.include_router(covers.router)
app.include_router(dds.router)
app.include_router(disband.router)
app.include_router(maintenance.router)
app.include_router(reports.router)
app.include_router(suppliers.router)
app.include_router(torg.router)
app.include_router(users.router)


@app.get("/api/version", tags=["Служебное"], summary="Версия API")
def api_version() -> dict[str, str]:
    return {"version": API_VERSION}


@app.get("/api/health", tags=["Служебное"], summary="Проверка живости")
def health() -> dict:
    row = db.fetch_one("SELECT COUNT(*) AS payments FROM payment")
    return {"status": "ok", "payments": row["payments"]}
