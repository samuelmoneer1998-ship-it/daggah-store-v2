import os
from datetime import datetime
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.getenv("DATABASE_URL")

app = FastAPI(title="Daggah Store v2")
app.mount("/static", StaticFiles(directory="static"), name="static")


def get_conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, sslmode="require")


def ensure_tables(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS transfers_visa (
            id SERIAL PRIMARY KEY,
            channel_code VARCHAR(16) NOT NULL DEFAULT 'CH-01',
            method VARCHAR(40) NOT NULL,
            reference_code VARCHAR(80),
            amount NUMERIC(12, 2) NOT NULL,
            details TEXT,
            executor_code VARCHAR(40),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS neighbor_loans (
            id SERIAL PRIMARY KEY,
            neighbor_name VARCHAR(120) NOT NULL,
            executor_code VARCHAR(40) NOT NULL,
            direction VARCHAR(30) NOT NULL,
            amount NUMERIC(12, 2) NOT NULL,
            note TEXT,
            camera_channel VARCHAR(16) NOT NULL DEFAULT 'CH-01',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)


class TransferIn(BaseModel):
    channel_code: str = "CH-01"
    method: str = Field(..., min_length=1)  # InstaPay | Vodafone Cash | Visa | custom
    reference_code: str | None = None
    amount: float = Field(..., gt=0)
    details: str | None = None
    executor_code: str | None = None


class NeighborLoanIn(BaseModel):
    neighbor_name: str = Field(..., min_length=1)
    executor_code: str = Field(..., min_length=1)
    direction: str  # OUT_FROM_DRAWER | RETURN_TO_DRAWER
    amount: float = Field(..., gt=0)
    note: str | None = None
    camera_channel: str = "CH-01"


@app.get("/")
def home():
    return FileResponse("static/index.html")


@app.get("/api/health")
def health():
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                return {"status": "ok", "db": cur.fetchone()["ok"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/overview")
def overview():
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                ensure_tables(cur)
                cameras = []
                try:
                    cur.execute(
                        "SELECT channel_code, label, stream_url, window_minutes FROM camera_channels ORDER BY channel_code"
                    )
                    cameras = cur.fetchall()
                except Exception:
                    conn.rollback()

                neighbors = []
                try:
                    cur.execute("SELECT name FROM neighbors WHERE is_active = TRUE ORDER BY name")
                    neighbors = [r["name"] for r in cur.fetchall()]
                except Exception:
                    conn.rollback()

                cur.execute("""
                    SELECT
                      COALESCE(SUM(CASE WHEN direction = 'OUT_FROM_DRAWER' THEN amount ELSE -amount END), 0) AS net_balance
                    FROM neighbor_loans
                """)
                loans_net = float(cur.fetchone()["net_balance"])

                cur.execute("SELECT COALESCE(SUM(amount), 0) AS total FROM transfers_visa")
                transfers_total = float(cur.fetchone()["total"])

        return {
            "cameras": cameras,
            "neighbors": neighbors,
            "neighbor_loans_net": loans_net,
            "transfers_total": transfers_total,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/transfers")
def list_transfers(limit: int = 50):
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                ensure_tables(cur)
                cur.execute(
                    """
                    SELECT id, channel_code, method, reference_code, amount, details, executor_code, created_at
                    FROM transfers_visa
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (min(max(limit, 1), 200),),
                )
                rows = cur.fetchall()
                for r in rows:
                    r["amount"] = float(r["amount"])
                    if isinstance(r.get("created_at"), datetime):
                        r["created_at"] = r["created_at"].isoformat()
                return {"items": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/transfers")
def create_transfer(payload: TransferIn):
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                ensure_tables(cur)
                cur.execute(
                    """
                    INSERT INTO transfers_visa (channel_code, method, reference_code, amount, details, executor_code)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, channel_code, method, reference_code, amount, details, executor_code, created_at
                    """,
                    (
                        payload.channel_code.strip() or "CH-01",
                        payload.method.strip(),
                        (payload.reference_code or "").strip() or None,
                        payload.amount,
                        (payload.details or "").strip() or None,
                        (payload.executor_code or "").strip() or None,
                    ),
                )
                row = cur.fetchone()
                row["amount"] = float(row["amount"])
                if isinstance(row.get("created_at"), datetime):
                    row["created_at"] = row["created_at"].isoformat()
                conn.commit()
                return {"item": row}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/neighbor-loans")
def list_neighbor_loans(limit: int = 50):
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                ensure_tables(cur)
                cur.execute(
                    """
                    SELECT id, neighbor_name, executor_code, direction, amount, note, camera_channel, created_at
                    FROM neighbor_loans
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (min(max(limit, 1), 200),),
                )
                rows = cur.fetchall()
                net = 0.0
                for r in rows:
                    amt = float(r["amount"])
                    r["amount"] = amt
                    net += amt if r["direction"] == "OUT_FROM_DRAWER" else -amt
                    if isinstance(r.get("created_at"), datetime):
                        r["created_at"] = r["created_at"].isoformat()
                return {"net_balance": net, "items": rows}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/neighbor-loans")
def create_neighbor_loan(payload: NeighborLoanIn):
    direction = payload.direction.strip().upper()
    if direction not in ("OUT_FROM_DRAWER", "RETURN_TO_DRAWER"):
        raise HTTPException(status_code=400, detail="Invalid direction")
    try:
        with get_conn() as conn:
            with conn.cursor() as cur:
                ensure_tables(cur)
                cur.execute(
                    """
                    INSERT INTO neighbor_loans (neighbor_name, executor_code, direction, amount, note, camera_channel)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, neighbor_name, executor_code, direction, amount, note, camera_channel, created_at
                    """,
                    (
                        payload.neighbor_name.strip(),
                        payload.executor_code.strip(),
                        direction,
                        payload.amount,
                        (payload.note or "").strip() or None,
                        payload.camera_channel.strip() or "CH-01",
                    ),
                )
                row = cur.fetchone()
                row["amount"] = float(row["amount"])
                if isinstance(row.get("created_at"), datetime):
                    row["created_at"] = row["created_at"].isoformat()
                conn.commit()
                return {"item": row}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
