"""Сопряжение инициирует локальный оператор с кодом или резервным файлом владельца."""

import hashlib
import hmac
import re
import secrets
import sqlite3
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field, SecretStr, field_validator

from server.app.database import Database
from server.app.schemas import APIModel

if TYPE_CHECKING:
    from greenhouse_net.discovery import Discovery


@dataclass(frozen=True)
class PairingContext:
    discovery: "Discovery"
    server_uuid: str
    server_fingerprint: str


class OwnerFile(APIModel):
    version: Literal[1]
    device_uuid: UUID
    device_id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    owner_secret: SecretStr = Field(min_length=32, max_length=128)


class DeviceItem(APIModel):
    device_uuid: UUID
    device_id: str


class PairingCode(DeviceItem):
    device_id: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]
    code: SecretStr = Field(strict=True)

    @field_validator("code")
    @classmethod
    def eight_digits(cls, value):
        if not re.fullmatch(r"[0-9]{8}", value.get_secret_value()):
            raise ValueError("Нужны восемь цифр")
        return value


class PairItem(DeviceItem):
    status: Literal["pending", "active", "revoking", "revoked"]


class DiscoveryPage(APIModel):
    items: list[DeviceItem]


class PairingPage(APIModel):
    items: list[PairItem]


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def find_device(context, owner):
    peer = context.discovery.get(str(owner.device_uuid))
    if peer is None:
        raise HTTPException(503, "Устройство сейчас не обнаружено в сети")
    if peer.device_id != owner.device_id:
        raise HTTPException(409, "Идентификатор обнаруженного прибора изменился")
    return peer


def confirm_code(context, request):
    from greenhouse_net.pairing_code import begin, finish
    from greenhouse_net.tls import pairing_hello

    peer = find_device(context, request)
    exchange, message = begin(
        request.code.get_secret_value(), str(request.device_uuid), request.device_id
    )
    try:
        status, response = pairing_hello(peer.host, peer.port, message)
    except (OSError, ValueError, RecursionError) as error:
        raise HTTPException(503, "Не получен ответ от теплицы") from error
    if status == 429:
        raise HTTPException(429, "Повторите попытку через минуту")
    if status == 404:
        raise HTTPException(409, "Для этого прибора необходимо настроить код сопряжения")
    if status != 200:
        raise HTTPException(503, "Устройство не подтвердило запрос")
    try:
        owner = OwnerFile.model_validate(finish(exchange, response))
    except (ValueError, TypeError, RecursionError) as error:
        raise HTTPException(403, "Код или ответ устройства не подтверждён") from error
    if owner.device_uuid != request.device_uuid or owner.device_id != request.device_id:
        raise HTTPException(409, "Ответ относится к другому устройству")
    return owner


def contact(peer, owner, method, data):
    from greenhouse_net.tls import CertificateMismatchError, pinned_json

    try:
        # Передача секрета только после проверки сертификата из файла владельца.
        status, reply = pinned_json(
            peer.host,
            peer.port,
            owner.fingerprint,
            method,
            "/v1/pairing",
            data,
            timeout=5,
            max_bytes=2048,
        )
    except CertificateMismatchError as error:
        raise HTTPException(403, "Сертификат прибора не совпал с файлом владельца") from error
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Не удалось подтвердить соединение с прибором") from error
    if status in (401, 403):
        raise HTTPException(403, "Прибор отклонил файл владельца")
    if status == 409 and method == "DELETE" and reply == {"error": "different owner server"}:
        # Прибор уже сопряжён с другим ПК. Старый ПК завершает локальный
        # отзыв после подтверждения от того же прибора; новую пару не трогаем.
        return
    if status == 409:
        raise HTTPException(409, "Прибор связан с другим сервером")
    if not (
        status == 200
        and isinstance(reply, dict)
        and reply.get("device_uuid") == str(owner.device_uuid)
    ):
        raise HTTPException(502, "Не получено подтверждение от ожидаемого прибора")


class PairingService:
    def __init__(self, database, context):
        self.database = database
        self.context = context
        self.lock = Lock()  # Парой управляет единственный локальный процесс оператора.

    def change(self, device_uuid: UUID, owner: OwnerFile | PairingCode, *, remove: bool):
        uid = str(device_uuid)
        if owner.device_uuid != device_uuid:
            raise HTTPException(409, "Выбранное устройство не совпадает с запросом")
        if not self.lock.acquire(blocking=False):
            raise HTTPException(409, "Дождитесь завершения операции сопряжения")
        try:
            if isinstance(owner, PairingCode):
                owner = confirm_code(self.context, owner)
            secret = owner.owner_secret.get_secret_value()
            if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", secret):
                raise HTTPException(422, "Некорректные реквизиты прибора")
            if remove:
                self._remove(uid, owner, secret)
                return None
            self._pair(uid, owner, secret)
            return PairItem(device_uuid=device_uuid, device_id=owner.device_id, status="active")
        finally:
            self.lock.release()

    def _pair(self, uid, owner, secret):
        peer = find_device(self.context, owner)
        # Идентификаторы в базе сохраняются даже после отвязки. История одного
        # прибора не может быть присвоена другому с тем же коротким именем.
        with self.database.connect(write=True) as db:
            row = db.execute("SELECT * FROM pairings WHERE device_uuid=?", (uid,)).fetchone()
            if row:
                if row["device_id"] != owner.device_id:
                    raise HTTPException(409, "Идентификатор прибора изменился")
                if row["status"] != "pending" and (
                    row["fingerprint"] != owner.fingerprint
                    or not hmac.compare_digest(row["owner_hash"], digest(secret))
                ):
                    raise HTTPException(403, "Неверный файл владельца")
            nonce = row["nonce"] if row else secrets.token_hex(32)
            if row is None:
                try:
                    db.execute(
                        """INSERT INTO pairings(device_uuid,device_id,fingerprint,owner_hash,
                               nonce,token_hash,status) VALUES (?,?,?,?,?,NULL,'pending')""",
                        (uid, owner.device_id, owner.fingerprint, digest(secret), nonce),
                    )
                except sqlite3.IntegrityError as error:
                    raise HTTPException(409, "Этот ID устройства уже занят") from error
        # Потерянное подтверждение/перезапуск: тот же файл и сохранённый nonce
        # восстанавливают тот же токен без записи открытого токена на диск.
        material = f"greenhouse/v1:{self.context.server_uuid}:{uid}:{nonce}".encode()
        token = hmac.new(secret.encode(), material, hashlib.sha256).hexdigest()
        try:
            contact(
                peer,
                owner,
                "POST",
                {
                    "owner_secret": secret,
                    "server_uuid": self.context.server_uuid,
                    "server_fingerprint": self.context.server_fingerprint,
                    "token": token,
                },
            )
        except HTTPException as error:
            if error.status_code == 403 and (
                row is None
                or (
                    row["status"] == "pending"
                    and row["fingerprint"] == owner.fingerprint
                    and hmac.compare_digest(row["owner_hash"], digest(secret))
                )
            ):
                # Подтверждённый отказ прибора не резервирует device_id.
                # Неопределённый исход доставки оставляем для надёжного повтора.
                with self.database.connect(write=True) as db:
                    db.execute(
                        "DELETE FROM pairings WHERE device_uuid=? AND status='pending'", (uid,)
                    )
            raise
        with self.database.connect(write=True) as db:
            db.execute("INSERT OR IGNORE INTO devices(device_id) VALUES (?)", (owner.device_id,))
            db.execute(
                """UPDATE pairings SET token_hash=?, fingerprint=?, owner_hash=?,
                       status='active' WHERE device_uuid=?""",
                (digest(token), owner.fingerprint, digest(secret), uid),
            )

    def _remove(self, uid, owner, secret):
        with self.database.connect(write=True) as db:
            row = db.execute("SELECT * FROM pairings WHERE device_uuid=?", (uid,)).fetchone()
            if row is None:
                return
            if (
                row["device_id"] != owner.device_id
                or row["fingerprint"] != owner.fingerprint
                or not hmac.compare_digest(row["owner_hash"], digest(secret))
            ):
                raise HTTPException(403, "Неверный файл владельца")
            if row["status"] == "revoked":
                return
            if row["status"] != "revoking":
                db.execute(
                    """UPDATE pairings SET status='revoking', token_hash=NULL, nonce=?
                       WHERE device_uuid=?""",
                    (secrets.token_hex(32), uid),
                )
        contact(
            find_device(self.context, owner),
            owner,
            "DELETE",
            {
                "owner_secret": secret,
                "server_uuid": self.context.server_uuid,
            },
        )
        with self.database.connect(write=True) as db:
            db.execute("UPDATE pairings SET status='revoked' WHERE device_uuid=?", (uid,))


def pairing_router(database: Database, context: PairingContext) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["Сопряжение"])
    service = PairingService(database, context)

    @router.get("/discovered-devices", response_model=DiscoveryPage)
    def discovered():
        return DiscoveryPage(
            items=[
                DeviceItem(device_uuid=peer.uuid, device_id=peer.device_id)
                for peer in context.discovery.peers()
            ]
        )

    @router.get("/pairings", response_model=PairingPage)
    def list_pairings():
        with database.connect() as db:
            rows = db.execute("""
                SELECT device_uuid,device_id,status FROM pairings WHERE status!='revoked'
                ORDER BY device_id
            """)
            return PairingPage(items=[PairItem(**dict(row)) for row in rows])

    @router.put("/pairings/{device_uuid}", response_model=PairItem)
    def pair(device_uuid: UUID, owner: OwnerFile | PairingCode):
        return service.change(device_uuid, owner, remove=False)

    @router.delete("/pairings/{device_uuid}", status_code=204)
    def unpair(device_uuid: UUID, owner: OwnerFile | PairingCode):
        service.change(device_uuid, owner, remove=True)
        return Response(status_code=204)

    return router
