from fastapi import FastAPI

from leedz import __version__
from leedz.settings import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="LeedZ API", version=__version__)

    @app.get("/health")
    async def health_check() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "git_sha": settings.git_sha}

    return app


app = create_app()
