"""Create the Flask application and run the local web process."""

import os

from flask import Flask

from .paths import PROJECT_ROOT


def create_app(test_config: dict | None = None) -> Flask:
    """Create one configured Flowinone web application.

    Background processing intentionally does not start here. WSGI servers may
    call this factory once per process, so worker ownership belongs to the
    separate ``python -m src.flowinone.workers`` runtime.
    """
    # Preserve the former run.py application's name and root asset paths.
    app = Flask("run", root_path=str(PROJECT_ROOT))
    app.config.from_mapping(
        FLOWINONE_DEV_TOOLS=False,
        FLOWINONE_AUTO_MIGRATE=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if test_config is not None:
        app.config.from_mapping(test_config)
    if app.config.get("TESTING") and not (
        test_config and "FLOWINONE_AUTO_MIGRATE" in test_config
    ):
        app.config["FLOWINONE_AUTO_MIGRATE"] = True

    # Delay source imports until explicit application construction. Importing
    # config, a worker, or a test module must never open a GUI or write files.
    from . import config

    if not app.config.get("TESTING"):
        config.ensure_db_routes(interactive=True)

    from .web.registration import register_routes, register_routes_debug

    register_routes(app)

    @app.get("/readyz")
    def ready():
        """Check the current Catalog database without rendering a browse page."""
        import sqlite3

        from sqlalchemy.exc import SQLAlchemyError

        from .resource_library.database import DatabaseUpgradeRequired
        from .web.database import request_database

        try:
            with request_database().engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1 FROM catalog_items LIMIT 1").first()
        except (DatabaseUpgradeRequired, SQLAlchemyError, sqlite3.Error, OSError):
            return "", 503
        return "", 200

    if app.config.get("FLOWINONE_DEV_TOOLS"):
        register_routes_debug(app)
    return app


def main() -> None:
    app = create_app()
    debug = os.environ.get("FLOWINONE_DEBUG", "0").lower() not in {
        "0",
        "false",
        "no",
    }
    app.run(host="127.0.0.1", debug=debug, port=5894)
