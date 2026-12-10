"""Приложение FastAPI. Запуск: python -m uvicorn server.app.main:app."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from secrets import compare_digest
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime

from server.app.config import Settings
from server.app.database import Database
from server.app.pairing import PairingContext, pairing_router
from server.app.repository import ConflictError, DeviceAuthorizationError, NotFoundError, Repository
from server.app.schemas import (
    Actuator,
    Command,
    CommandCreate,
    CommandPage,
    CommandResult,
    CommandStatus,
    DeviceId,
    DeviceState,
    Reading,
    ReadingCreate,
    ReadingPage,
    ReadingSummary,
)


def _make_app(database: Database, *, lan: bool) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        database.initialize()
        yield

    application = FastAPI(
        title="Умная теплица — API",
        description="Мониторинг DHT11 и MCP3008, ручное управление светодиодом и сервоприводом.",
        version="0.2.0",
        lifespan=lifespan,
        docs_url=None if lan else "/docs",
        redoc_url=None if lan else "/redoc",
        openapi_url=None if lan else "/openapi.json",
    )

    @application.exception_handler(NotFoundError)
    async def not_found_handler(_: Request, error: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @application.exception_handler(DeviceAuthorizationError)
    async def unauthorized(_: Request, error: DeviceAuthorizationError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"detail": "Токен прибора отклонён"})

    @application.exception_handler(ConflictError)
    async def conflict_handler(_: Request, error: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @application.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, error: RequestValidationError) -> JSONResponse:
        # Не возвращаем исходный ввод: он может содержать NaN/Infinity и не быть JSON.
        if request.url.path.startswith("/api/v1/pairings"):
            # Валидация может включить лишние поля из файла владельца даже в loc.
            return JSONResponse(
                status_code=422, content={"detail": "Некорректные данные сопряжения"}
            )
        details = [
            {"loc": item["loc"], "msg": item["msg"], "type": item["type"]}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    return application


def local_operator(request: Request) -> None:
    try:
        local = request.client is not None and ip_address(request.client.host).is_loopback
        host = urlsplit("//" + request.headers.get("host", "")).hostname
    except ValueError:
        local, host = False, None
    if not local or host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, detail="Эта операция доступна только на ПК оператора")
    if request.headers.get("origin") or request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, detail="Для операции требуется приложение PyQt")


def create_device_app(settings: Settings) -> FastAPI:
    """LAN HTTPS: загрузка показаний, получение и подтверждение собственных команд."""
    database = Database(settings.database_path)
    repository = Repository(database)
    application = _make_app(database, lan=True)

    @application.post(
        "/api/v1/devices/{device_id}/readings", response_model=Reading, status_code=201
    )
    def upload(
        device_id: DeviceId,
        payload: ReadingCreate,
        response: Response,
        x_api_key: Annotated[str | None, Header()] = None,
    ):
        reading, created = repository.add_reading(device_id, payload, paired_token=x_api_key or "")
        response.status_code = 201 if created else 200
        return reading

    @application.get("/api/v1/devices/{device_id}/commands/pending", response_model=list[Command])
    def pending_commands(
        device_id: DeviceId,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
        x_api_key: Annotated[str | None, Header()] = None,
    ) -> list[Command]:
        return repository.pending_commands(device_id, limit, paired_token=x_api_key or "")

    @application.post(
        "/api/v1/devices/{device_id}/commands/{command_id}/result", response_model=Command
    )
    def complete_command(
        device_id: DeviceId,
        command_id: UUID,
        result: CommandResult,
        x_api_key: Annotated[str | None, Header()] = None,
    ) -> Command:
        return repository.complete_command(
            device_id, str(command_id), result, paired_token=x_api_key or ""
        )

    return application


def create_app(
    settings: Settings | None = None, *, pairing: PairingContext | None = None
) -> FastAPI:
    settings = settings or Settings.from_env()
    database = Database(settings.database_path)
    repository = Repository(database)
    application = _make_app(database, lan=False)

    def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
        if settings.api_key is not None and not compare_digest(
            (x_api_key or "").encode(), settings.api_key.encode()
        ):
            raise HTTPException(status_code=401, detail="Неверный или отсутствующий X-API-Key")

    protected = [Depends(require_api_key)]
    if pairing is not None:
        if not settings.api_key:
            raise ValueError("Для режима сопряжения нужен ключ оператора")
        protected.insert(0, Depends(local_operator))
        application.include_router(pairing_router(database, pairing), dependencies=protected)
    router = APIRouter(prefix="/api/v1/devices/{device_id}", dependencies=protected)

    @application.get("/health", tags=["Состояние сервера"])
    def health() -> dict[str, str]:
        with database.connect() as connection:
            connection.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    @router.post("/readings", response_model=Reading, status_code=201, tags=["Показания"])
    def add_reading(device_id: DeviceId, payload: ReadingCreate, response: Response) -> Reading:
        reading, created = repository.add_reading(device_id, payload)
        response.status_code = 201 if created else 200
        return reading

    @router.get("/readings", response_model=ReadingPage, tags=["Показания"])
    def readings(
        device_id: DeviceId,
        start: AwareDatetime | None = None,
        end: AwareDatetime | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ReadingPage:
        if start is not None and end is not None and start > end:
            raise HTTPException(status_code=422, detail="start должен быть не позже end")
        return repository.readings(device_id, start=start, end=end, limit=limit, offset=offset)

    @router.get("/readings/summary", response_model=ReadingSummary, tags=["Показания"])
    def reading_summary(device_id: DeviceId, sample_id: UUID) -> ReadingSummary:
        """Сутки до выбранного замера. Для разницы за час допуск составляет ±60 секунд."""
        return repository.reading_summary(device_id, sample_id)

    @router.get("/state", response_model=DeviceState, tags=["Состояние устройства"])
    def state(device_id: DeviceId) -> DeviceState:
        return repository.state(device_id, settings.online_timeout_seconds)

    @router.post("/commands", response_model=Command, status_code=201, tags=["Ручные команды"])
    def create_command(device_id: DeviceId, payload: CommandCreate, response: Response) -> Command:
        if pairing is not None and payload.actuator not in (Actuator.LIGHT, Actuator.SERVO):
            raise HTTPException(422, detail="Доступны только светодиод и сервопривод")
        command, created = repository.create_command(device_id, payload, paired=pairing is not None)
        response.status_code = 201 if created else 200
        return command

    @router.get("/commands", response_model=CommandPage, tags=["Ручные команды"])
    def commands(
        device_id: DeviceId,
        status: CommandStatus | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> CommandPage:
        return repository.commands(device_id, status=status, limit=limit, offset=offset)

    @router.get("/commands/pending", response_model=list[Command], tags=["Raspberry Pi"])
    def pending_commands(
        device_id: DeviceId,
        limit: Annotated[int, Query(ge=1, le=100)] = 20,
    ) -> list[Command]:
        return repository.pending_commands(device_id, limit)

    @router.get("/commands/{command_id}", response_model=Command, tags=["Ручные команды"])
    def command(device_id: DeviceId, command_id: UUID) -> Command:
        return repository.command(device_id, str(command_id))

    @router.post("/commands/{command_id}/result", response_model=Command, tags=["Raspberry Pi"])
    def complete_command(
        device_id: DeviceId,
        command_id: UUID,
        result: CommandResult,
    ) -> Command:
        return repository.complete_command(device_id, str(command_id), result)

    application.include_router(router)
    return application


app = create_app()
