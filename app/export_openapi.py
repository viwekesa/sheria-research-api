"""Print the OpenAPI contract: `uv run python -m app.export_openapi > openapi.json`."""

import json

from app.core.config import AppEnv, Settings
from app.main import create_app


def render_openapi() -> str:
    # Explicit settings so the contract never depends on the caller's environment.
    settings = Settings(app_env=AppEnv.DEV, api_prefix="/api/v1", log_level="WARNING")
    return json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    print(render_openapi(), end="")
