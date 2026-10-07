from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import text

from app.api import forecasts, inventory, replenishment, suppliers
from app.api.dependencies import SessionDep
from app.logging_setup import configure_logging


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    yield


app = FastAPI(title="Syncora Service Parts Platform API", lifespan=lifespan)
app.include_router(inventory.router)
app.include_router(forecasts.router)
app.include_router(suppliers.router)
app.include_router(replenishment.router)


@app.get("/health")
def health(session: SessionDep) -> JSONResponse:
    try:
        session.exec(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "error", "database": "error"})
    return JSONResponse(content={"status": "ok", "database": "ok"})
