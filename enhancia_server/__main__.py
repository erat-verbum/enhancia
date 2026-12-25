"""Run the enhancia-server process."""
from __future__ import annotations

import logging

import uvicorn

from .api import create_app
from .config import Config


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    config = Config.from_env()
    app = create_app(config)
    uvicorn.run(app, host=config.host, port=config.port, workers=1, log_level="info")


if __name__ == "__main__":
    main()
