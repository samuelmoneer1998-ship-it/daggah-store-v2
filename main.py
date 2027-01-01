import os
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.getenv("DATABASE_URL")

app = FastAPI(title="Daggah Store v2")
app.mount("/static", StaticFiles(directory="static"), name="static")


def get_conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row, sslmode="require")


class NeighborLoanIn(BaseModel):
    neighbor_name: str
    executor_code: str
    direction: str  # OUT_FROM_DRAWER | RETURN_TO_DRAWER
    amount: float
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
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT channel_code, label, stream_url, window_minutes FROM camera_channels ORDER BY channel_code")
            cameras = cur.fetchall()
            cur.execute("SELECT name FROM neighbors WHERE is_active = TRUE ORDER BY name")
            neighbors = [r["name"] for r in cur.fetchall()]
            cur.execute("""
                SELECT
                  COALESCE(SUM(CASE WHEN direction = 'OUT_FROM_DRAWER' THEN amount ELSE -amount END), 0) AS net_balance
                FROM neighbor_loans
            """)
            loans_net = float(cur.fetchone()["net_balance"])
    return {
        "cameras": cameras,
        "neighbors": neighbors,
        "neighbor_loans_net": loans_net,
    }
