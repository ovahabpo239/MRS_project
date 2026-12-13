import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from feed import __version__
from feed.features import FeatureReader, FeatureStoreError, RedisFeatures, UserFeatures
from feed.logging_setup import configure_logging
from feed.telemetry import setup_telemetry

SERVICE_NAME = "feed"
log = logging.getLogger("feed")


class Status(BaseModel):
    status: str


class Ping(BaseModel):
    message: str
    service: str
    version: str


def create_app(features: FeatureReader | None = None) -> FastAPI:
    """The app. Tests pass a feature reader; otherwise REDIS_URL decides whether there is one.

    Like ingest, it trusts the user id it is given: only the web app's server side may call it.
    """
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
    store = features or RedisFeatures.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if store:
            store.close()

    app = FastAPI(title="Resonance Feed", version=__version__, lifespan=lifespan)

    @app.get("/healthz", response_model=Status, tags=["ops"])
    def healthz() -> Status:
        """Liveness: the process is up."""
        return Status(status="ok")

    @app.get(
        "/readyz",
        response_model=Status,
        tags=["ops"],
        responses={503: {"model": Status, "description": "The feature store is unreachable"}},
    )
    def readyz() -> JSONResponse:
        """Readiness: the feature store answers. Always ready when none is configured."""
        if store is None or store.ready():
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "unavailable"}, status.HTTP_503_SERVICE_UNAVAILABLE)

    @app.get("/v1/ping", response_model=Ping, tags=["feed"])
    def ping() -> Ping:
        log.info("ping handled", extra={"route": "/v1/ping"})
        return Ping(message="pong", service=SERVICE_NAME, version=__version__)

    @app.get(
        "/v1/users/{user_id}/features",
        response_model=UserFeatures,
        tags=["features"],
        responses={
            404: {"description": "No events from this user yet"},
            503: {"description": "The feature store is unreachable or not configured"},
        },
    )
    def user_features(
        user_id: Annotated[str, Path(min_length=1, max_length=128)],
    ) -> UserFeatures:
        """The user's online features, written by the streaming job seconds after an event."""
        if store is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no feature store configured")
        try:
            found = store.get(user_id)
        except FeatureStoreError as error:
            log.error("feature store failed", extra={"error": str(error)})
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "feature store unavailable"
            ) from None
        if found is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no features for this user")
        return found

    instrumented = setup_telemetry(app, SERVICE_NAME, __version__)
    log.info(
        "feed started",
        extra={
            "telemetry": instrumented,
            "version": __version__,
            "features": store is not None,
        },
    )
    return app


app = create_app()
