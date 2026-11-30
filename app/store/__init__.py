"""Authoritative unified SQLite library store and migration lifecycle (RM-12)."""

from .migrations import (
    IncompatibleSchemaError,
    LegacySchemaError,
    LibraryNotInitializedError,
    MigrationError,
    downgrade,
    init_library,
    migration_status,
    upgrade,
    validate_library_schema,
)
from .privacy import (
    harden_library_sidecars,
    harden_private_dir,
    harden_private_file,
    private_temp_dir,
    validate_containment,
)
from .sqlite import QueryFilters, SQLiteStore, UpsertResult
from .vector_repo import EmbeddingProfile, SQLiteVectorStore
from .vectors import VectorStore

__all__ = [
    "EmbeddingProfile",
    "IncompatibleSchemaError",
    "LegacySchemaError",
    "LibraryNotInitializedError",
    "MigrationError",
    "QueryFilters",
    "SQLiteStore",
    "SQLiteVectorStore",
    "UpsertResult",
    "VectorStore",
    "downgrade",
    "harden_library_sidecars",
    "harden_private_dir",
    "harden_private_file",
    "init_library",
    "migration_status",
    "private_temp_dir",
    "upgrade",
    "validate_containment",
    "validate_library_schema",
]
