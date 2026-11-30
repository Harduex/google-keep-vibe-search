"""Tests for Task 005 privacy boundaries: no-store headers, redaction, L4/L5 guards, zero stray writes."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import secrets
import subprocess
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from app.core import security
from app.core.config import settings
from app.core.redact import RedactingAccessLogFilter, scrub_sensitive_text, strip_query_string
from app.main import _install_log_filters, app
from app.services.llm_client import LLMClient, is_local_provider, validate_provider_endpoint
from tests.fixtures.stubs import StubCrossEncoder, StubEmbedder, StubLLM, stub_spacy_load


@contextmanager
def _stubbed_app_models():
    with (
        mock.patch("sentence_transformers.SentenceTransformer", StubEmbedder),
        mock.patch("app.core.lifespan.SentenceTransformer", StubEmbedder),
        mock.patch("sentence_transformers.CrossEncoder", StubCrossEncoder),
        mock.patch("app.services.verification_service.CrossEncoder", StubCrossEncoder),
        mock.patch("app.core.lifespan.LLMClient", StubLLM),
        mock.patch("spacy.load", side_effect=stub_spacy_load),
        mock.patch("spacy.cli.download"),
    ):
        yield


@pytest.fixture(autouse=True)
def _clean_limiter():
    security.reset_rate_limiter()
    yield
    security.reset_rate_limiter()


def test_no_store_headers_on_all_api_responses_including_errors(tmp_path, monkeypatch):
    lib_dir = tmp_path / "lib"
    monkeypatch.setenv("LIBRARY_DIR", str(lib_dir))
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "google_keep_path", "")

    with _stubbed_app_models(), TestClient(app, raise_server_exceptions=False) as client:
        for method, url, kwargs in [
            ("GET", "/api/ready", {}),
            ("GET", "/api/library/status", {}),
            ("GET", "/api/all-notes", {}),
            ("GET", "/api/tags", {}),
            ("GET", "/api/preferences", {}),
            ("GET", "/api/attachments/missing-id", {}),
        ]:
            resp = client.request(method, url, **kwargs)
            assert resp.headers.get("cache-control") == "no-store", f"{url} missing no-store"
            assert resp.headers.get("pragma") == "no-cache"
            assert resp.headers.get("x-content-type-options") == "nosniff"

        # Early 413 from outermost size middleware still carries no-store headers.
        oversized = client.post(
            "/api/search",
            content=b"tiny",
            headers={"Content-Length": str(security.MAX_REQUEST_BYTES + 1)},
        )
        assert oversized.status_code == 413
        assert oversized.headers.get("cache-control") == "no-store"

        # Rate-limit 429 still carries no-store headers.
        for _ in range(security.RATE_LIMIT_REQUESTS):
            client.get("/api/search")
        throttled = client.get("/api/search")
        assert throttled.status_code == 429
        assert throttled.headers.get("cache-control") == "no-store"


def test_access_log_filter_and_scrubbers_strip_query_and_secrets():
    sentinel = f"ZZSECRET_{secrets.token_hex(6)}"
    assert strip_query_string(f"/api/tags/sample-notes?tag={sentinel}") == "/api/tags/sample-notes"

    scrubbed = scrub_sensitive_text(
        f"Authorization: Bearer {sentinel} sk-{sentinel} http://owner:{sentinel}@127.0.0.1:1234/v1"
    )
    assert sentinel not in scrubbed

    flt = RedactingAccessLogFilter()
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:50000", "GET", f"/api/tags/sample-notes?tag={sentinel}", "1.1", 400),
        exc_info=None,
    )
    assert flt.filter(record) is True
    rendered = record.getMessage()
    assert sentinel not in rendered
    assert "GET" in rendered
    assert "400" in rendered


def test_access_log_filter_omits_private_path_segments():
    sentinel = f"ZZPRIVATEPATH_{secrets.token_hex(8)}"
    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:50000", "GET", f"/api/notes/{sentinel}", "1.1", 404),
        exc_info=None,
    )
    RedactingAccessLogFilter().filter(record)
    assert sentinel not in record.getMessage()
    assert "GET" in record.getMessage()
    assert "404" in record.getMessage()


@pytest.mark.parametrize(
    ("method", "status", "expected_method"),
    [
        ("GET", 200, "GET"),
        ("POST", 201, "POST"),
        ("GET", 204, "GET"),
        ("GET", 304, "GET"),
        ("GET", 400, "GET"),
        ("POST", 404, "POST"),
        ("GET", 429, "GET"),
        ("PRIVATE_METHOD", 500, "other"),
        ("GET", 503, "GET"),
    ],
)
def test_installed_uvicorn_access_logging_emits_only_method_and_status(
    method, status, expected_method, monkeypatch, capsys
):
    from uvicorn import Config
    from uvicorn.config import LOGGING_CONFIG

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi"):
        logger = logging.getLogger(name)
        for attribute in ("handlers", "filters", "level", "propagate", "disabled"):
            monkeypatch.setattr(logger, attribute, getattr(logger, attribute))
    access_logger = logging.getLogger("uvicorn.access")
    access_logger.filters = []

    Config("app.main:app", log_config=deepcopy(LOGGING_CONFIG), use_colors=False)
    _install_log_filters()
    _install_log_filters()
    sentinel = f"ZZACCESS_{secrets.token_hex(8)}"
    access_logger.info(
        '%s - "%s %s HTTP/%s" %d',
        "192.0.2.1:50000",
        method,
        f"/api/notes/{sentinel}?query={sentinel}",
        "1.1",
        status,
    )

    output = capsys.readouterr()
    assert "Logging error" not in output.err
    if status < 400:
        assert output.out == ""
    else:
        assert f"method={expected_method} status={status}" in output.out
    for private_value in (sentinel, "192.0.2.1", "/api/notes", "query=", "HTTP/1.1"):
        assert private_value not in output.out + output.err
    assert "PRIVATE_METHOD" not in output.out + output.err


def test_validation_error_omits_submitted_private_input():
    sentinel = f"ZZINVALIDINPUT_{secrets.token_hex(8)}"
    client = TestClient(app)
    response = client.post("/api/library/restore", json={"backup_path": {"private": sentinel}})
    assert response.status_code == 422
    assert sentinel not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "backup_path"]
    assert response.json()["detail"][0]["type"] == "string_type"


def test_validation_error_omits_private_dictionary_keys(monkeypatch):
    from app.core.dependencies import get_chat_service

    sentinel = f"ZZINVALIDKEY_{secrets.token_hex(8)}"
    monkeypatch.setitem(app.dependency_overrides, get_chat_service, lambda: object())
    response = TestClient(app).post(
        "/api/chat", json={"messages": [], "date_range": {sentinel: {}}}
    )
    assert response.status_code == 422
    assert sentinel not in response.text
    assert response.json()["detail"][0]["loc"] == ["body", "date_range"]


def test_sentinel_free_diagnostics_on_library_import_restore_and_unhandled_errors(
    tmp_path, monkeypatch, caplog, capsys
):
    sentinel = f"ZZPATHLEAK_{secrets.token_hex(8)}"
    lib_dir = tmp_path / "lib"
    monkeypatch.setenv("LIBRARY_DIR", str(lib_dir))
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "google_keep_path", "")

    with (
        caplog.at_level(logging.WARNING),
        _stubbed_app_models(),
        TestClient(app, raise_server_exceptions=False) as client,
    ):
        # 1. Failing import carrying sentinel in path
        r_imp = client.post("/api/library/import", json={"path": str(tmp_path / sentinel)})
        assert r_imp.status_code in (400, 404, 500)
        assert sentinel not in r_imp.text

        # 2. Failing restore carrying sentinel in backup_path / unreadable data
        bad_backup = tmp_path / f"{sentinel}.sqlite3"
        bad_backup.write_text(f"corrupt {sentinel}", encoding="utf-8")
        r_res = client.post("/api/library/restore", json={"backup_path": str(bad_backup)})
        assert r_res.status_code == 400
        assert sentinel not in r_res.text

        # 3. Unhandled internal route exception handled by global redacted handler
        def boom(*a, **kw):
            raise RuntimeError(f"internal payload={sentinel}")

        monkeypatch.setattr(client.app.state.note_service, "get_all_notes_with_metadata", boom)
        r_err = client.get("/api/all-notes")
        assert r_err.status_code == 500
        assert r_err.headers.get("cache-control") == "no-store"
        assert sentinel not in r_err.text

    captured = capsys.readouterr()
    assert sentinel not in captured.out
    assert sentinel not in captured.err
    assert sentinel not in "\n".join(rec.getMessage() for rec in caplog.records)


def test_local_mode_guard_and_keyless_restored_startup(monkeypatch):
    assert is_local_provider("ollama", "http://127.0.0.1:11434") is True
    assert is_local_provider("openai", "http://localhost:1234/v1") is True
    assert is_local_provider("openai", "https://api.openai.com/v1") is False

    # Loopback allowed in local mode without key
    local_client = LLMClient(
        model="openai/local-model",
        api_base="http://127.0.0.1:1234/v1",
        api_key=None,
        local_mode=True,
    )
    assert local_client._base_kwargs()["api_base"] == "http://127.0.0.1:1234/v1"

    # Non-loopback or missing api_base or embedded creds refused in local mode (L4)
    for bad_base in (None, "", "https://api.openai.com/v1", "http://user:pass@127.0.0.1:11434"):
        with pytest.raises(ValueError):
            validate_provider_endpoint("openai/m", bad_base, local_mode=True)

    # Runtime override attempting to switch local client to hosted endpoint fails
    with pytest.raises(ValueError):
        local_client._base_kwargs(api_base="https://api.openai.com/v1")

    # Hosted client initializes with empty key (allows opening restored library),
    # but refuses inference without a key (L5).
    hosted_no_key = LLMClient(
        model="openai/gpt-4o-mini",
        api_base="https://api.openai.com/v1",
        api_key="",
        local_mode=False,
    )
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        hosted_no_key._base_kwargs()


def test_zero_stray_writes_outside_disposable_library(tmp_path, isolate_cache_dir, monkeypatch):
    lib_dir = tmp_path / "isolated_lib_only"
    monkeypatch.setenv("LIBRARY_DIR", str(lib_dir))
    monkeypatch.setattr(settings, "library_dir", str(lib_dir))
    monkeypatch.setattr(settings, "google_keep_path", "")

    cache_path = Path(isolate_cache_dir)
    before_cache = sorted(p.relative_to(cache_path) for p in cache_path.rglob("*"))

    with _stubbed_app_models(), TestClient(app) as client:
        client.get("/api/ready")
        client.get("/api/library/status")
        client.get("/api/preferences")
        client.patch("/api/preferences", json={"theme": "DARK"})
        client.get("/api/all-notes")
        client.get("/api/tags")

    after_cache = sorted(p.relative_to(cache_path) for p in cache_path.rglob("*"))
    assert after_cache == before_cache
    assert (lib_dir / "library.sqlite3").exists()


@pytest.mark.asyncio
async def test_uvicorn_error_output_omits_unhandled_exception_payload(monkeypatch):
    import h11
    from uvicorn.protocols.http.flow_control import FlowControl
    from uvicorn.protocols.http.h11_impl import RequestResponseCycle

    from app.core.dependencies import get_note_service

    sentinel = f"ZZASGIPAYLOAD_{secrets.token_hex(8)}"

    class BrokenNotes:
        def get_all_notes_with_metadata(self):
            raise RuntimeError(sentinel)

    monkeypatch.setitem(app.dependency_overrides, get_note_service, lambda: BrokenNotes())
    wire = bytearray()
    transport = mock.Mock()
    transport.write.side_effect = wire.extend
    conn = h11.Connection(h11.SERVER)
    conn.receive_data(b"GET /api/all-notes HTTP/1.1\r\nHost: localhost\r\n\r\n")
    conn.next_event()
    conn.next_event()
    message_event = asyncio.Event()
    message_event.set()
    output = io.StringIO()
    handler = logging.StreamHandler(output)
    logger = logging.getLogger("uvicorn.error")
    logger.addHandler(handler)
    try:
        cycle = RequestResponseCycle(
            scope={
                "type": "http",
                "asgi": {"version": "3.0", "spec_version": "2.3"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": "/api/all-notes",
                "raw_path": b"/api/all-notes",
                "query_string": b"",
                "root_path": "",
                "headers": [(b"host", b"localhost"), (b"content-length", b"0")],
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8000),
            },
            conn=conn,
            transport=transport,
            flow=FlowControl(transport),
            logger=logger,
            access_logger=logging.getLogger("uvicorn.access"),
            access_log=True,
            default_headers=[],
            message_event=message_event,
            on_response=lambda: None,
        )
        cycle.more_body = False
        await cycle.run_asgi(app)
    finally:
        logger.removeHandler(handler)

    assert b"500 Internal Server Error" in wire
    assert sentinel not in wire.decode()
    assert sentinel not in output.getvalue()
    assert "RuntimeError" in output.getvalue()


def test_build_agent_model_enforces_hosted_key_and_local_mode_guards(monkeypatch):
    from app.core.config import settings
    from app.services.agent.model_factory import build_agent_model

    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "llm_api_base_url", "https://api.openai.com/v1")
    monkeypatch.setattr(settings, "llm_api_key", "")
    with pytest.raises(ValueError, match="LLM_API_KEY"):
        build_agent_model()

    monkeypatch.setattr(settings, "llm_provider", "ollama")
    monkeypatch.setattr(settings, "llm_api_base_url", "https://api.openai.com/v1")
    monkeypatch.setattr(settings, "llm_api_key", "sk-test")
    with pytest.raises(ValueError, match="Local mode"):
        build_agent_model()

    monkeypatch.setattr(settings, "llm_provider", "ollama")
    monkeypatch.setattr(settings, "llm_api_base_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "llm_api_key", "")
    model = build_agent_model()
    assert model is not None


def _read_windows_sddl(target: Path, acl_file: Path) -> str:
    subprocess.run(
        ["icacls", str(target), "/save", str(acl_file), "/q"],
        check=True,
        capture_output=True,
    )
    lines = [line.strip() for line in acl_file.read_text(encoding="utf-16-le").splitlines() if line]
    assert len(lines) >= 2
    return lines[-1]


def _assert_protected_owner_only_dacl(sddl: str, owner_sid: str, *, is_dir: bool) -> None:
    expected_ace = f"(A;OICI;FA;;;{owner_sid})" if is_dir else f"(A;;FA;;;{owner_sid})"
    assert sddl.startswith("D:P")
    assert ";;;WD)" not in sddl
    assert sddl.count("(") == 1
    assert sddl.endswith(expected_ace)


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
@pytest.mark.parametrize("is_dir", [True, False])
def test_windows_hardening_removes_explicit_other_principal_grants(tmp_path, is_dir):
    from app.store.privacy import _windows_owner_sid, harden_private_dir, harden_private_file

    owner_sid = _windows_owner_sid()
    assert owner_sid is not None
    target = tmp_path / "private"
    if is_dir:
        target.mkdir()
    else:
        target.write_bytes(b"synthetic")
    subprocess.run(
        ["icacls", str(target), "/grant", "*S-1-1-0:(R)"],
        check=True,
        capture_output=True,
    )
    before_sddl = _read_windows_sddl(target, tmp_path / "synthetic-before-acl.txt")
    assert ";;;WD)" in before_sddl
    if is_dir:
        harden_private_dir(target)
    else:
        harden_private_file(target)
    after_sddl = _read_windows_sddl(target, tmp_path / "synthetic-after-acl.txt")
    _assert_protected_owner_only_dacl(after_sddl, owner_sid, is_dir=is_dir)


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
def test_windows_hardening_refuses_unresolved_owner(tmp_path, monkeypatch):
    from app.store import privacy

    monkeypatch.setattr(privacy, "_windows_owner_sid", lambda: None)
    monkeypatch.delenv("USERNAME", raising=False)
    with pytest.raises(OSError):
        privacy.harden_private_dir(tmp_path / "private")


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
def test_windows_hardening_refuses_failed_acl_api(tmp_path, monkeypatch):
    import ctypes

    from app.store import privacy

    monkeypatch.setattr(
        ctypes, "WinDLL", mock.Mock(side_effect=OSError("synthetic ACL API unavailable"))
    )
    with pytest.raises(OSError):
        privacy.harden_private_dir(tmp_path / "private")


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
def test_windows_hardening_refuses_rejected_security_descriptor(tmp_path, monkeypatch):
    import ctypes

    from app.store import privacy

    native_api = mock.Mock()
    native_api.ConvertStringSecurityDescriptorToSecurityDescriptorW.return_value = 0
    monkeypatch.setattr(ctypes, "WinDLL", mock.Mock(return_value=native_api))
    with pytest.raises(OSError):
        privacy.harden_private_dir(tmp_path / "private")


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
@pytest.mark.parametrize("operation", ["open", "upgrade", "downgrade", "status", "init"])
def test_opening_existing_library_hardens_parent_before_writes(tmp_path, monkeypatch, operation):
    import sqlite3

    from app.store import SQLiteStore, downgrade, init_library, migration_status, upgrade
    from app.store.privacy import _windows_owner_sid

    owner_sid = _windows_owner_sid()
    assert owner_sid is not None
    library_path = tmp_path / "private" / "library.sqlite3"
    wal_path = Path(f"{library_path}-wal")
    original = SQLiteStore(library_path, create=True)
    original.close_all()
    wal_path.write_bytes(b"")
    subprocess.run(
        ["icacls", str(library_path.parent), "/grant", "*S-1-1-0:(OI)(CI)R"],
        check=True,
        capture_output=True,
    )
    for file_target in (library_path, wal_path):
        subprocess.run(
            ["icacls", str(file_target), "/grant", "*S-1-1-0:(R)"],
            check=True,
            capture_output=True,
        )
    for ordinal, (target, is_dir) in enumerate(
        [(library_path.parent, True), (library_path, False), (wal_path, False)]
    ):
        before_sddl = _read_windows_sddl(target, tmp_path / f"synthetic-initial-{ordinal}.txt")
        assert ";;;WD)" in before_sddl
    connect = sqlite3.connect
    inspected = False

    def assert_private_before_connect(*args, **kwargs):
        nonlocal inspected
        if not inspected:
            for ordinal, (target, is_dir) in enumerate(
                [(library_path.parent, True), (library_path, False), (wal_path, False)]
            ):
                sddl = _read_windows_sddl(
                    target, tmp_path / f"synthetic-before-connect-{ordinal}.txt"
                )
                _assert_protected_owner_only_dacl(sddl, owner_sid, is_dir=is_dir)
            inspected = True
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", assert_private_before_connect)

    reopened = None
    try:
        if operation == "open":
            reopened = SQLiteStore(library_path)
        elif operation == "upgrade":
            upgrade(library_path)
        elif operation == "downgrade":
            downgrade(library_path, target_version=0)
        elif operation == "status":
            migration_status(library_path)
        else:
            init_library(library_path)
        after_sddl = _read_windows_sddl(library_path.parent, tmp_path / "synthetic-parent-acl.txt")
        _assert_protected_owner_only_dacl(after_sddl, owner_sid, is_dir=True)
        assert inspected
    finally:
        if reopened is not None:
            reopened.close_all()


def test_failed_connection_hardening_closes_unregistered_connection(tmp_path, monkeypatch):
    import sqlite3

    from app.store import SQLiteStore
    from app.store import sqlite as sqlite_module

    library_path = tmp_path / "private" / "library.sqlite3"
    store = SQLiteStore(library_path, create=True)
    connection = sqlite3.connect(library_path, isolation_level=None)
    monkeypatch.setattr(sqlite_module.sqlite3, "connect", lambda *args, **kwargs: connection)
    monkeypatch.setattr(
        sqlite_module,
        "harden_library_sidecars",
        mock.Mock(side_effect=OSError("synthetic ACL failure")),
    )
    try:
        with pytest.raises(OSError):
            store.schema_version()
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
    finally:
        connection.close()
        store.close_all()


def test_connect_rw_closes_connection_on_pragma_failure(tmp_path, monkeypatch):
    import sqlite3

    from app.store import migrations as migrations_module

    library_path = tmp_path / "private" / "library.sqlite3"
    library_path.parent.mkdir(parents=True)
    real_conn = sqlite3.connect(library_path, isolation_level=None)

    class FailingPragmaConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner
            self.row_factory = inner.row_factory

        def execute(self, *args, **kwargs):
            raise sqlite3.OperationalError("synthetic pragma failure")

        def close(self) -> None:
            self._inner.close()

    monkeypatch.setattr(
        migrations_module.sqlite3,
        "connect",
        lambda *args, **kwargs: FailingPragmaConn(real_conn),
    )
    monkeypatch.setattr(migrations_module, "harden_private_dir", lambda path: Path(path))
    try:
        with pytest.raises(sqlite3.OperationalError, match="synthetic pragma failure"):
            migrations_module._connect_rw(library_path)
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            real_conn.commit()
    finally:
        real_conn.close()


def test_directory_path_rejected_before_hardening(tmp_path, monkeypatch):
    from app.store import (
        IncompatibleSchemaError,
        SQLiteStore,
        downgrade,
        init_library,
        migration_status,
    )
    from app.store import migrations as migrations_module
    from app.store import privacy
    from app.store import sqlite as sqlite_module
    from app.store import upgrade, validate_library_schema

    outer = tmp_path / "outer"
    target_dir = outer / "subdir"
    target_dir.mkdir(parents=True)
    dir_calls: list[Path] = []
    file_calls: list[Path] = []
    sidecar_calls: list[Path] = []

    def record_dir(path):
        p = Path(path)
        dir_calls.append(p)
        return p

    def record_file(path):
        p = Path(path)
        file_calls.append(p)
        return p

    def record_sidecars(path):
        sidecar_calls.append(Path(path))

    monkeypatch.setattr(privacy, "harden_private_dir", record_dir)
    monkeypatch.setattr(privacy, "harden_private_file", record_file)
    monkeypatch.setattr(migrations_module, "harden_private_dir", record_dir)
    monkeypatch.setattr(migrations_module, "harden_library_sidecars", record_sidecars)
    monkeypatch.setattr(sqlite_module, "harden_library_sidecars", record_sidecars)

    for fn in (
        lambda: SQLiteStore(target_dir),
        lambda: SQLiteStore(target_dir, create=True),
        lambda: validate_library_schema(target_dir),
        lambda: migration_status(target_dir),
        lambda: init_library(target_dir),
        lambda: upgrade(target_dir),
        lambda: downgrade(target_dir),
    ):
        with pytest.raises(IncompatibleSchemaError):
            fn()
    with pytest.raises(IsADirectoryError):
        privacy.harden_library_sidecars(target_dir)
    assert dir_calls == []
    assert file_calls == []
    assert sidecar_calls == []


def test_harden_library_sidecars_hardens_resolved_target_directory(tmp_path, monkeypatch):
    from app.store import privacy

    link_dir = tmp_path / "link_dir"
    real_dir = tmp_path / "real_dir"
    link_dir.mkdir()
    real_dir.mkdir()
    link_db = link_dir / "library.sqlite3"
    real_db = real_dir / "library.sqlite3"
    real_db.write_bytes(b"")
    real_wal = real_dir / "library.sqlite3-wal"
    real_wal.write_bytes(b"")

    original_resolve = Path.resolve

    def fake_resolve(self, strict=False):
        if self == link_db:
            return real_db
        return original_resolve(self, strict=strict)

    dir_calls: list[Path] = []
    file_calls: list[Path] = []
    monkeypatch.setattr(Path, "resolve", fake_resolve)
    monkeypatch.setattr(
        privacy,
        "harden_private_dir",
        lambda path: dir_calls.append(Path(path)) or Path(path),
    )
    monkeypatch.setattr(
        privacy,
        "harden_private_file",
        lambda path: file_calls.append(Path(path)) or Path(path),
    )

    privacy.harden_library_sidecars(link_db)
    assert link_dir in dir_calls
    assert real_dir in dir_calls
    assert real_db in file_calls
    assert real_wal in file_calls


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL boundary")
def test_windows_hardening_oserror_sets_winerror(tmp_path, monkeypatch):
    import ctypes

    from app.store import privacy

    native_api = mock.Mock()
    native_api.ConvertStringSecurityDescriptorToSecurityDescriptorW.return_value = 1
    native_api.GetSecurityDescriptorDacl.return_value = 1

    def fake_get_dacl(desc, present_ptr, dacl_ptr, defaulted_ptr):
        ctypes.cast(present_ptr, ctypes.POINTER(ctypes.c_int))[0] = 1
        ctypes.cast(dacl_ptr, ctypes.POINTER(ctypes.c_void_p))[0] = 1
        return 1

    native_api.GetSecurityDescriptorDacl.side_effect = fake_get_dacl
    native_api.SetNamedSecurityInfoW.return_value = 5
    monkeypatch.setattr(ctypes, "WinDLL", mock.Mock(return_value=native_api))
    with pytest.raises(PermissionError) as exc_info:
        privacy.harden_private_dir(tmp_path / "private")
    assert exc_info.value.winerror == 5
