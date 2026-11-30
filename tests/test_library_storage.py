from pathlib import Path

from app.core.config import Settings, default_library_dir


def test_default_library_is_inside_checkout_regardless_of_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    expected = Path(__file__).resolve().parents[1] / ".runtime" / "library"
    settings = Settings(_env_file=None, library_dir="", library_path="")
    assert default_library_dir() == expected
    assert Path(settings.resolved_library_path) == expected / "library.sqlite3"


def test_explicit_library_location_keeps_precedence(tmp_path):
    settings = Settings(
        _env_file=None,
        library_dir=str(tmp_path / "directory"),
        library_path=str(tmp_path / "explicit.sqlite3"),
    )
    assert Path(settings.resolved_library_path) == tmp_path / "explicit.sqlite3"
