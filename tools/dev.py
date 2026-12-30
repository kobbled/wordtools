#!/usr/bin/env python3
"""Run everything on this computer the way Caddy serves it on the Pi, with Kiwix's pages from the real server:

  KIWIX_URL=http://wikipi.local BOOKS_DB=data/books.db WIKIGRAPH_DB=data/graph.db ... python tools/dev.py [port]

/ is the front page, /graph/ and /books/ the pages, /words/ this app, and the rest goes to KIWIX_URL.
"""
import os
import sys
from pathlib import Path

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Mount, Route

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.main import STATIC, Pages, app as words  # noqa: E402

KIWIX = httpx.AsyncClient(base_url=os.environ["KIWIX_URL"], timeout=60)
DROP = {"content-encoding", "content-length", "transfer-encoding", "connection"}


async def kiwix(request: Request) -> Response:
    if request.scope["path"] in OLD:
        return RedirectResponse(OLD[request.scope["path"]], 302)
    path = request.scope["raw_path"].decode() + (f"?{request.url.query}" if request.url.query else "")
    r = await KIWIX.get("/" if path == "/kiwix/" else path)
    return Response(r.content, r.status_code, {k: v for k, v in r.headers.items() if k.lower() not in DROP})


OLD = {      # the ZIMs' own front pages
    "/content/gutenberg_en_all/Home": "/books/",
    "/content/wikipedia_en_all_maxi/User:The_other_Kiwix_guy/Landing": "/graph/",
}


async def slash(request: Request) -> Response:
    return RedirectResponse(request.url.path + "/")


server = Starlette(routes=[
    *(Route(f"/{p}", slash) for p in ("graph", "books", "words", "kiwix")),
    Mount("/words", words), *(Mount(f"/{p}", Pages(directory=STATIC / p, html=True)) for p in ("graph", "books", "shared")),
    Route("/", lambda r: Pages(directory=STATIC / "home").file_response(STATIC / "home/index.html", os.stat(STATIC / "home/index.html"), r.scope)),
    Route("/{rest:path}", kiwix),
])

if __name__ == "__main__":
    uvicorn.run(server, port=int(sys.argv[1]) if len(sys.argv) > 1 else 8765)
