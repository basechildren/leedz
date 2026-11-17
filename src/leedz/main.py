from fastapi import FastAPI
from leedz import __version__

def create_app() -> FastAPI:
    app = FastAPI(title="LeedZ API", version=__version__)
    @app.get("/health")
    async def health_check() -> dict[str, str]:
        return {"status": "ok"}
    return app

app = create_app()