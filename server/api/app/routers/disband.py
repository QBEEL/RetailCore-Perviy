"""Подтверждения на расформирование наборов в Честном Знаке."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, security
from ..security import User

router = APIRouter(prefix="/api/marking/disband", tags=["Маркировка"])


class Batch(BaseModel):
    inn: str = Field(pattern=r"^(?:[0-9]{10}|[0-9]{12})$")
    contour: Literal["sandbox", "production"]
    codes: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        min_length=1, max_length=1000)
    composition: str = Field(pattern=r"^[a-f0-9]{64}$")


class Decision(BaseModel):
    state: Literal["approved", "rejected"]


def _can_review_own(user: User) -> bool:
    return user.is_admin and user.login == "e.ivanov"


def _scope(batch: Batch, user: User) -> tuple:
    codes = sorted(set(batch.codes))
    if len(codes) != len(batch.codes) or any(code != code.strip() for code in codes):
        raise HTTPException(422, "Нужны уникальные коды наборов без пробелов по краям.")
    return user.id, batch.inn, batch.contour, codes, batch.composition


@router.post("")
def request(batch: Batch, user: User = Depends(security.current_user)) -> dict:
    scope = _scope(batch, user)
    with db.cursor() as cursor:
        cursor.execute(
            """UPDATE disband_request SET state = 'expired'
               WHERE requester_id = %s AND inn = %s AND contour = %s
                 AND codes = %s AND composition = %s AND state IN ('pending', 'approved')
                 AND created_at <= now() - interval '24 hours'""", scope)
        cursor.execute(
            """INSERT INTO disband_request (requester_id, inn, contour, codes, composition)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (requester_id, inn, contour, composition)
               WHERE state IN ('pending', 'approved')
               DO UPDATE SET composition = EXCLUDED.composition
               WHERE disband_request.codes = EXCLUDED.codes
               RETURNING id, state""", scope)
        row = cursor.fetchone()
        if not row:
            raise HTTPException(409, "Список кодов в заявке отличается.")
        return row


@router.get("")
def pending(user: User = Depends(security.admin_only)) -> list[dict]:
    # Клиент 3.15.33 использует own как запрет на открытие заявки.
    return db.fetch_all(
        """SELECT r.id, r.inn, r.contour, r.codes, r.created_at,
                  u.login AS requester, (r.requester_id = %s AND NOT %s) AS own
           FROM disband_request r JOIN app_user u ON u.id = r.requester_id
           WHERE r.state = 'pending' AND r.created_at > now() - interval '24 hours'
           ORDER BY r.created_at, r.id""", (user.id, _can_review_own(user)))


@router.post("/{request_id}/decision")
def decide(request_id: int, decision: Decision,
           user: User = Depends(security.admin_only)) -> dict:
    row = db.fetch_one(
        """UPDATE disband_request SET state = %s, reviewer_id = %s, reviewed_at = now(),
                  self_review_override = (requester_id = %s)
           WHERE id = %s AND (requester_id <> %s OR %s) AND state = 'pending'
             AND created_at > now() - interval '24 hours'
           RETURNING id, state""",
        (decision.state, user.id, user.id, request_id, user.id, _can_review_own(user)))
    if not row:
        raise HTTPException(409, "Заявка недоступна или заведена под вашей учётной записью.")
    return row


@router.post("/{request_id}/use")
def consume(request_id: int, batch: Batch,
            user: User = Depends(security.current_user)) -> dict:
    row = db.fetch_one(
        """UPDATE disband_request SET state = 'used', used_at = now()
           WHERE id = %s AND requester_id = %s AND inn = %s AND contour = %s
             AND codes = %s AND composition = %s AND state = 'approved'
             AND created_at > now() - interval '24 hours'
           RETURNING id, state""", (request_id, *_scope(batch, user)))
    if not row:
        raise HTTPException(409, "Подтверждение отсутствует, истекло или уже использовано.")
    return row
