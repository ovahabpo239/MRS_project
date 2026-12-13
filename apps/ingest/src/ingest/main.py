import logging
import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from opentelemetry import metrics
from pydantic import BaseModel

from ingest import __version__
from ingest.events import Accepted, EventBatch
from ingest.logging_setup import configure_logging
from ingest.publisher import KafkaPublisher, Publisher, PublishError
from ingest.telemetry import setup_telemetry

SERVICE_NAME = "ingest"
log = logging.getLogger("ingest")


class Status(BaseModel):
    status: str


def create_app(publisher: Publisher | None = None) -> FastAPI:
    """The app. Tests pass a publisher; otherwise a Kafka one is created at startup.

    INGEST_TOKEN, when set, is required as a bearer token. Ingest takes user_id as given, so only
    trusted servers (the web app's server side) may call it: in a cluster it is not exposed, and
    the token guards it when it is.
    """
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
    # Empty counts as unset: compose passes INGEST_TOKEN="" when the host has none.
    token = os.environ.get("INGEST_TOKEN") or None
    counter = metrics.get_meter(SERVICE_NAME).create_counter(
        "ingest.events", unit="{event}", description="Events accepted, by type"
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if app.state.publisher is None:
            app.state.publisher = KafkaPublisher.from_env()
        yield
        app.state.publisher.close()

    app = FastAPI(title="Resonance Ingest", version=__version__, lifespan=lifespan)
    app.state.publisher = publisher

    def get_publisher(request: Request) -> Publisher:
        current: Publisher = request.app.state.publisher
        return current

    def check_token(authorization: Annotated[str | None, Header()] = None) -> None:
        if token is None:
            return
        scheme, _, given = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(given, token):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing or wrong bearer token")

    @app.get("/healthz", response_model=Status, tags=["ops"])
    def healthz() -> Status:
        """Liveness: the process is up."""
        return Status(status="ok")

    @app.get(
        "/readyz",
        response_model=Status,
        tags=["ops"],
        responses={503: {"model": Status, "description": "Kafka or the registry is unreachable"}},
    )
    def readyz(publisher: Annotated[Publisher, Depends(get_publisher)]) -> JSONResponse:
        """Readiness: the broker has the topic and the registry has the schema."""
        if publisher.ready():
            return JSONResponse({"status": "ok"})
        return JSONResponse({"status": "unavailable"}, status.HTTP_503_SERVICE_UNAVAILABLE)

    @app.post(
        "/v1/events",
        response_model=Accepted,
        status_code=status.HTTP_202_ACCEPTED,
        tags=["events"],
        dependencies=[Depends(check_token)],
        responses={
            401: {"description": "INGEST_TOKEN is set and the bearer token is missing or wrong"},
            503: {"description": "The broker did not acknowledge every event; retry the batch"},
        },
    )
    def post_events(
        batch: EventBatch, publisher: Annotated[Publisher, Depends(get_publisher)]
    ) -> Accepted:
        """Publishes 1-100 events once Kafka has acknowledged all of them.

        Retrying a batch after a 503 is safe: events are deduplicated downstream by event_id.
        """
        try:
            publisher.publish(batch.events, datetime.now(UTC))
        except PublishError as error:
            log.error("publish failed", extra={"error": str(error), "count": len(batch.events)})
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "events not stored") from None
        for event in batch.events:
            counter.add(1, {"event_type": event.event_type})
        log.info("events accepted", extra={"count": len(batch.events)})
        return Accepted(accepted=len(batch.events))

    instrumented = setup_telemetry(app, SERVICE_NAME, __version__)
    log.info("ingest started", extra={"telemetry": instrumented, "version": __version__})
    return app


app = create_app()
