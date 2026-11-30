import hashlib
from pathlib import Path

ENV_EXAMPLE_SHA256 = "d6accaf0c312d455bd39bc16393f6612e128d1e91d8b130ff9d11d72b424b219"


def test_env_example_frozen():
    env_example_path = Path(__file__).parent.parent / ".env.example"
    assert env_example_path.exists(), ".env.example file not found"
    current_hash = hashlib.sha256(env_example_path.read_bytes()).hexdigest()
    assert current_hash == ENV_EXAMPLE_SHA256, "config is frozen — use constants.py"
