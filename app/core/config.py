import os
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import field_validator
from pydantic_settings import BaseSettings


def default_library_dir() -> Path:
    """Return the Git-ignored library directory anchored to this checkout."""
    return Path(__file__).resolve().parents[2] / ".runtime" / "library"


class Settings(BaseSettings):
    # Optional source export path: empty or offline/absent is valid because the
    # SQLite library is authoritative and must open with the export offline.
    google_keep_path: str = ""

    # Explicit bootstrap storage location for the unified SQLite library.
    # Overrides the project-local default without changing the source export location.
    library_dir: str = ""
    library_path: str = ""

    # Default source_key namespace for the Keep source.
    default_source_key: str = "keep"

    # Search
    max_results: int = 300
    search_threshold: float = 0.3
    embedding_model: str = "paraphrase-multilingual-MiniLM-L12-v2"
    image_search_threshold: float = 0.2

    # LLM (OpenAI-compatible API)
    llm_api_base_url: str = "http://localhost:11434"
    llm_api_key: str = ""
    llm_model: str = "ornith-1.0-9b"
    llm_provider: str = "ollama"
    llm_temperature: float = 0.1
    llm_max_tokens: int = 2048
    llm_context_window: int = 131072
    chat_context_notes: int = 10

    # Agent mode
    agent_max_steps: int = 5

    # Image search
    enable_image_search: bool = False

    # Legacy cache path (retained for backward compatibility during RM-12 cutover)
    cache_dir: str = ""

    # Conversation
    chat_max_recent_messages: int = 6
    chat_summarization_threshold: int = 12

    # Cache control
    force_cache_refresh: bool = False

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    @field_validator("llm_api_base_url")
    @classmethod
    def validate_llm_api_base_url(cls, v: str) -> str:
        """Reject credential-bearing provider URLs (L5)."""
        if not v:
            return v
        parsed = urlsplit(v)
        if parsed.username is not None or parsed.password is not None:
            raise ValueError(
                "LLM_API_BASE_URL must not embed credentials; inject keys via LLM_API_KEY."
            )
        return v

    @property
    def resolved_library_path(self) -> str:
        if self.library_path:
            return str(Path(self.library_path))
        return str(Path(self.resolved_library_dir) / "library.sqlite3")

    @property
    def resolved_library_dir(self) -> str:
        if self.library_path:
            return str(Path(self.library_path).parent)
        if self.library_dir:
            return str(Path(self.library_dir))
        return str(default_library_dir())

    @property
    def resolved_api_base_url(self) -> str:
        return self.llm_api_base_url.rstrip("/")

    @property
    def resolved_litellm_model(self) -> str:
        """Build the LiteLLM model string based on provider."""
        provider = self.llm_provider.lower()
        if provider == "ollama":
            return f"ollama_chat/{self.llm_model}"
        if provider == "openai":
            return f"openai/{self.llm_model}"
        return f"{provider}/{self.llm_model}"

    @property
    def resolved_cache_dir(self) -> str:
        if self.cache_dir:
            return self.cache_dir
        return os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "cache",
        )

    @property
    def notes_cache_file(self) -> str:
        return os.path.join(self.resolved_cache_dir, "notes_cache.json")

    @property
    def resolved_store_db_path(self) -> str:
        return self.resolved_library_path


settings = Settings()
