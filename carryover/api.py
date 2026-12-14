"""Optional HTTP API over the same engine as the command line (FastAPI).

Start: ./serve.sh  (listens on 127.0.0.1:8000; interactive docs at /docs)
The API reads and writes local folders, so it binds to localhost only.
"""

import json
import os
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from . import __version__
from .cli import EXIT_INPUT, EXIT_LOCKED, EXIT_OK, EXIT_QUEUE, execute_mark, execute_run
from .pack import PackError, load_pack
from .store import read_jsonl

app = FastAPI(
    title="Brookmere review carry-over",
    version=__version__,
    description="Carries engineer reviews across extraction pipeline versions. Same engine and outputs as "
                "`python3 -m carryover run`. A wrong carry is worse than a lost review: uncertain matches go "
                "to the queue with a reason.",
)

STATUS = {EXIT_OK: "ok", EXIT_QUEUE: "needs_attention", EXIT_INPUT: "input_error", EXIT_LOCKED: "locked"}


class RunRequest(BaseModel):
    pack_dir: str = Field(..., description="Folder holding the pack (sources.jsonl, claims_v<N>.jsonl, ...)")
    out_dir: str = Field("out", description="Folder for outputs and the undo ledger")
    prior_carry: Optional[str] = Field(None, description="carryover.jsonl from an earlier run, if the pack "
                                                         "holds only the newer versions")
    max_queue_fraction: Optional[float] = Field(None, ge=0, le=1)


class RunResponse(BaseModel):
    status: Literal["ok", "needs_attention", "input_error", "locked"]
    exit_code: int
    result: Optional[dict] = None
    messages: list[str] = []


class MarkRequest(BaseModel):
    out_dir: str = "out"
    carry_id: str
    by: str = Field(..., min_length=1, description="Engineer recording the change")
    note: str = ""


class MarkResponse(BaseModel):
    status: Literal["ok", "input_error", "locked"]
    exit_code: int
    message: str


def _out_file(out_dir, name):
    path = os.path.join(out_dir, name)
    if not os.path.isfile(path):
        raise HTTPException(404, f"{name} not found in {out_dir}; run the tool first")
    return path


@app.get("/health")
def health():
    return {"status": "ok", "version": __version__}


@app.post("/runs", response_model=RunResponse, summary="Carry reviews through every claims version in a pack")
def create_run(req: RunRequest):
    code, result, messages = execute_run(req.pack_dir, req.out_dir, None, req.prior_carry, req.max_queue_fraction)
    if code == EXIT_LOCKED:
        raise HTTPException(409, "; ".join(messages))
    return RunResponse(status=STATUS[code], exit_code=code, result=result, messages=messages)


@app.get("/runs/summary", summary="Counts per step and region from the last run in out_dir")
def get_summary(out_dir: str = "out"):
    with open(_out_file(out_dir, "summary.json"), encoding="utf-8") as f:
        return json.load(f)


@app.get("/runs/rows", summary="Scored output rows (carryover.jsonl), optionally filtered")
def get_rows(out_dir: str = "out", action: Optional[Literal["carry", "queue"]] = None,
             region: Optional[str] = None, limit: int = Query(500, ge=1, le=100000), offset: int = Query(0, ge=0)):
    rows = read_jsonl(_out_file(out_dir, "carryover.jsonl"))
    rows = [r for r in rows if (action is None or r.get("action") == action)
            and (region is None or r.get("region") == region)]
    return {"total": len(rows), "rows": rows[offset:offset + limit]}


@app.get("/runs/queue", summary="The queue, high priority first, with the reason for each item")
def get_queue(out_dir: str = "out"):
    rows = [r for r in read_jsonl(_out_file(out_dir, "carryover.jsonl")) if r.get("action") == "queue"]
    rows.sort(key=lambda r: (r.get("priority") != "high", r.get("region", ""), r.get("claim_id", "")))
    return {"total": len(rows), "rows": rows}


@app.get("/runs/lost", summary="Reviews not carried in the final step, with reasons")
def get_lost(out_dir: str = "out"):
    steps = os.path.join(out_dir, "steps")
    if not os.path.isdir(steps):
        raise HTTPException(404, f"no steps in {out_dir}; run the tool first")
    lost_files = sorted(f for f in os.listdir(steps) if f.endswith("_lost.jsonl"))
    if not lost_files:
        return {"total": 0, "rows": []}
    rows = read_jsonl(os.path.join(steps, lost_files[-1]))
    return {"step": lost_files[-1].removesuffix("_lost.jsonl"), "total": len(rows), "rows": rows}


@app.get("/runs/issues", summary="Input rows quarantined by validation")
def get_issues(out_dir: str = "out"):
    rows = read_jsonl(_out_file(out_dir, "issues.jsonl"))
    return {"total": len(rows), "rows": rows}


def _mark(req: MarkRequest, redo: bool):
    code, message = execute_mark(req.out_dir, req.carry_id, req.by, req.note, redo=redo)
    if code == EXIT_LOCKED:
        raise HTTPException(409, message)
    if code == EXIT_INPUT:
        raise HTTPException(404, message)
    return MarkResponse(status="ok", exit_code=code, message=message)


@app.post("/carries/undo", response_model=MarkResponse, summary="Undo one carried review (applied on the next run)")
def undo(req: MarkRequest):
    return _mark(req, redo=False)


@app.post("/carries/redo", response_model=MarkResponse, summary="Reinstate an undone carry (applied on the next run)")
def redo(req: MarkRequest):
    return _mark(req, redo=True)


@app.get("/packs/validate", summary="Check a pack and list input issues without running")
def validate(pack_dir: str):
    try:
        pack = load_pack(pack_dir)
    except PackError as e:
        raise HTTPException(422, str(e)) from None
    return {"versions": pack.versions, "reviews": {str(v): len(r) for v, r in pack.reviews.items()},
            "issues": pack.issues}
