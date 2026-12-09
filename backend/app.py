# backend/app.py - TetherFlow backend (Module 5). Thin FastAPI wrapper around the orchestrator.
# v1: health only. Endpoints are added one at a time, each verified.
from fastapi import FastAPI

app = FastAPI(title="TetherFlow", version="0.1.0")


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "tetherflow-backend"}
