"""Case review endpoints: analyst proposes, a supervisor approves a definitive block."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from scoring_api.auth import Principal, require

router = APIRouter(prefix="/v1/cases", tags=["cases"])

Status = Literal["pending", "pending_approval", "closed_fraud", "closed_legit"]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["fraud", "legit"]


@router.get("")
async def list_cases(request: Request, status: Status = "pending",
                     limit: int = Query(50, ge=1, le=200),
                     _: Principal = Depends(require("analyst", "supervisor"))):
    async with request.app.state.db.connection() as conn:
        cur = await conn.execute(
            """SELECT c.id, c.transaction_id, c.status, c.shap, c.created_at,
                      a.decision, a.mode, a.model_version
                 FROM cases c LEFT JOIN audit_log a USING (transaction_id)
                WHERE c.status = %s ORDER BY c.created_at DESC LIMIT %s""", (status, limit))
        rows = await cur.fetchall()
    keys = ["id", "transaction_id", "status", "shap", "created_at", "decision", "mode", "model_version"]
    return [dict(zip(keys, row)) for row in rows]


@router.post("/{case_id}/verdict")
async def verdict(case_id: int, body: Verdict, request: Request,
                  who: Principal = Depends(require("analyst", "supervisor"))):
    """Analyst: closes a legitimate case or proposes fraud (needs approval).
    Supervisor: approves the proposed fraud or overrides it as legitimate."""
    async with request.app.state.db.connection() as conn:
        async with conn.transaction():
            row = await (await conn.execute(
                "SELECT transaction_id, status FROM cases WHERE id = %s FOR UPDATE",
                (case_id,))).fetchone()
            if row is None:
                raise HTTPException(404, "case not found")
            tx, status = row
            if who.role == "analyst":
                if status != "pending":
                    raise HTTPException(409, f"case is {status}")
                await conn.execute(
                    'INSERT INTO case_verdicts (case_id, "user", verdict) VALUES (%s, %s, %s)',
                    (case_id, who.user, body.verdict))
                new_status = "pending_approval" if body.verdict == "fraud" else "closed_legit"
            else:
                if status != "pending_approval":
                    raise HTTPException(409, f"case is {status}")
                proposer = await (await conn.execute(
                    'SELECT "user" FROM case_verdicts WHERE case_id = %s ORDER BY id DESC LIMIT 1',
                    (case_id,))).fetchone()
                if proposer and proposer[0] == who.user:
                    raise HTTPException(403, "approval needs a second user")
                await conn.execute(
                    """UPDATE case_verdicts SET approver = %s, verdict = %s
                        WHERE id = (SELECT max(id) FROM case_verdicts WHERE case_id = %s)""",
                    (who.user, body.verdict, case_id))
                new_status = "closed_fraud" if body.verdict == "fraud" else "closed_legit"
            await conn.execute("UPDATE cases SET status = %s WHERE id = %s", (new_status, case_id))
            if new_status.startswith("closed"):
                await conn.execute(
                    """INSERT INTO labels (transaction_id, is_fraud, source) VALUES (%s, %s, %s)
                       ON CONFLICT DO NOTHING""",
                    (tx, new_status == "closed_fraud", who.role))
    return {"id": case_id, "status": new_status}
