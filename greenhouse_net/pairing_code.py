"""Одноразовый обмен SPAKE2 для получения реквизитов выбранной теплицы."""

import base64
import hashlib
import json
import re

from cryptography.fernet import Fernet, InvalidToken
from spake2 import SPAKE2_A, SPAKE2_B
from spake2.spake2 import SPAKEError


def password_key(code: str, uid: str) -> bytes:
    if not re.fullmatch(r"[0-9]{8}", code):
        raise ValueError("Нужны восемь цифр")
    # На Pi этот расчёт не выполняется: результат записывается при подготовке.
    return hashlib.scrypt(
        code.encode("ascii"),
        salt=b"greenhouse/code/v1/" + uid.encode("ascii"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
        maxmem=32 * 1024 * 1024,
    )


def _roles(uid, device_id):
    return {
        "idA": b"greenhouse/operator/v1",
        "idB": f"greenhouse/pi/v1/{uid}/{device_id}".encode("ascii"),
    }


def begin(code, uid, device_id):
    client = SPAKE2_A(password_key(code, uid), **_roles(uid, device_id))
    return client, client.start().hex()


def _cipher(exchange, message):
    if not isinstance(message, str) or not re.fullmatch("[0-9a-f]{66}", message):
        raise ValueError("Неверный формат обмена")
    try:
        key = exchange.finish(bytes.fromhex(message))
    except (SPAKEError, AssertionError, ArithmeticError) as exc:
        raise ValueError("Некорректное сообщение сопряжения") from exc
    return Fernet(base64.urlsafe_b64encode(key))


def answer(key, message, owner):
    device = SPAKE2_B(key, **_roles(owner["device_uuid"], owner["device_id"]))
    response = device.start().hex()
    # Только обладатель кода может открыть реквизиты именно этого обмена.
    sealed = _cipher(device, message).encrypt(json.dumps(owner).encode())
    return {"message": response, "sealed": sealed.decode("ascii")}


def finish(client, response):
    if not isinstance(response, dict) or not isinstance(response.get("sealed"), str):
        raise ValueError("Прибор не подтвердил сопряжение")
    cipher = _cipher(client, response.get("message"))
    try:
        return json.loads(cipher.decrypt(response["sealed"].encode("ascii")))
    except InvalidToken as exc:
        raise ValueError("Не удалось проверить код или ответ прибора") from exc
