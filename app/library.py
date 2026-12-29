"""Shared library for RiTa Lab: saved grammars (and later pools/outputs) as JSON files.

  GET    /api/library?kind=grammar   list {id, kind, name, updated}
  GET    /api/library/{id}           the stored document
  PUT    /api/library/{id}           store a document (JSON object with a "name")
  DELETE /api/library/{id}

LAN-only and unauthenticated, like the rest of wikipi, so it is deliberately small:
ids are [a-z0-9-] (no paths), documents are capped in size and count, and writes are atomic.
"""
import json
import os
import re
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

LIB_DIR = Path(os.environ.get("LIBRARY_DIR", "/srv/library"))
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
KINDS = {"grammar", "pool", "output", "table"}
MAX_BYTES = 512 * 1024
MAX_ITEMS = 2000

router = APIRouter(prefix="/api/library", tags=["library"])


def _path(doc_id: str) -> Path:
    if not ID_RE.match(doc_id):
        raise HTTPException(400, "id must be 1-80 chars of a-z, 0-9 and -")
    return LIB_DIR / f"{doc_id}.json"


@router.get("")
def list_docs(kind: str | None = None):
    items = []
    if LIB_DIR.is_dir():
        for p in LIB_DIR.glob("*.json"):
            try:
                d = json.loads(p.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if kind and d.get("kind") != kind:
                continue
            items.append({"id": p.stem, "kind": d.get("kind"), "name": d.get("name", p.stem),
                          "updated": d.get("updated", 0)})
    items.sort(key=lambda d: str(d["name"]).lower())
    return {"items": items, "writable": os.access(LIB_DIR, os.W_OK)}


@router.get("/{doc_id}")
def get_doc(doc_id: str):
    p = _path(doc_id)
    if not p.is_file():
        raise HTTPException(404, "not found")
    return json.loads(p.read_text("utf-8"))


@router.put("/{doc_id}")
async def put_doc(doc_id: str, request: Request):
    p = _path(doc_id)
    body = await request.body()
    if len(body) > MAX_BYTES:
        raise HTTPException(413, f"document larger than {MAX_BYTES // 1024} KB")
    try:
        doc = json.loads(body)
    except ValueError:
        raise HTTPException(400, "body must be JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("name"), str) or not doc["name"].strip():
        raise HTTPException(400, "document must be an object with a non-empty name")
    if doc.get("kind", "grammar") not in KINDS:
        raise HTTPException(400, f"kind must be one of {sorted(KINDS)}")
    LIB_DIR.mkdir(parents=True, exist_ok=True)
    if not p.exists() and sum(1 for _ in LIB_DIR.glob("*.json")) >= MAX_ITEMS:
        raise HTTPException(507, "library is full")
    doc["id"] = doc_id
    doc.setdefault("kind", "grammar")
    doc.setdefault("updated", int(time.time() * 1000))
    doc["saved"] = int(time.time() * 1000)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, p)
    return {"id": doc_id, "updated": doc["updated"], "saved": doc["saved"]}


@router.delete("/{doc_id}")
def delete_doc(doc_id: str):
    p = _path(doc_id)
    if not p.is_file():
        raise HTTPException(404, "not found")
    p.unlink()
    return {"id": doc_id, "deleted": True}
