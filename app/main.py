import logging

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.library_activity import LibraryActivityMiddleware
from app.core.lifespan import lifespan
from app.core.redact import RedactingAccessLogFilter, RedactingServerLogFilter, safe_exc
from app.core.security import (
    ALLOW_CREDENTIALS,
    ALLOWED_HEADERS,
    ALLOWED_METHODS,
    ALLOWED_ORIGINS,
    limit_request_size,
    no_store_headers,
    rate_limit,
)
from app.routes import (
    chat,
    connections,
    embeddings,
    images,
    imports,
    library,
    notes,
    organize,
    preferences,
    search,
    stats,
    tags,
)

log = logging.getLogger("app.main")


def _install_log_filters() -> None:
    for handler in logging.getLogger("uvicorn.access").handlers:
        if isinstance(handler.formatter, uvicorn.logging.AccessFormatter):
            # The access filter replaces Uvicorn's request tuple with method and status.
            handler.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))

    for name, filter_class in (
        ("uvicorn.access", RedactingAccessLogFilter),
        ("uvicorn.error", RedactingServerLogFilter),
    ):
        logger = logging.getLogger(name)
        if not any(isinstance(f, filter_class) for f in logger.filters):
            logger.addFilter(filter_class())


_install_log_filters()

app = FastAPI(title="Google Keep Vibe Search", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def redacted_validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    """Return field/category metadata without submitted values or validator messages."""
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {"loc": list(error["loc"][:2]), "type": error["type"]} for error in exc.errors()
            ]
        },
    )


@app.exception_handler(Exception)
async def redacted_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Prevent unhandled route errors from echoing note text, paths, or secrets (L3)."""
    err_tag = safe_exc(exc)
    log.error("unhandled request error: exc=%s", err_tag)
    headers = (
        {
            "Cache-Control": "no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        }
        if request.url.path.startswith("/api")
        else None
    )
    return JSONResponse(
        status_code=500,
        content={"detail": f"Internal server error: {err_tag}"},
        headers=headers,
    )


# See app/core/security.py: this app is single-user and loopback-only, so the origin
# list is enumerated and credentials are off.
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=ALLOW_CREDENTIALS,
    allow_methods=ALLOWED_METHODS,
    allow_headers=ALLOWED_HEADERS,
)

# Registration order is reversed at request time: no_store_headers is added last so it
# wraps limit_request_size and rate_limit and tags even early 413/429/500 responses.
app.middleware("http")(rate_limit)
app.middleware("http")(limit_request_size)
app.add_middleware(LibraryActivityMiddleware)
app.middleware("http")(no_store_headers)

app.include_router(search.router)
app.include_router(chat.router)
app.include_router(notes.router)
app.include_router(tags.router)
app.include_router(stats.router)
app.include_router(images.router)
app.include_router(embeddings.router)
app.include_router(connections.router)
app.include_router(organize.router)
app.include_router(imports.router)
app.include_router(preferences.router)
app.include_router(library.router)

if __name__ == "__main__":
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
