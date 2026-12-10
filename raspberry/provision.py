"""Однократная подготовка индивидуального комплекта прибора на ПК."""

import argparse
import secrets
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

from greenhouse_net.pairing_code import password_key
from greenhouse_net.tls import generate_certificate
from raspberry.identity import Identity, secret_hash, valid_device_id, write_json


def provision(output: Path, device_id=None, *, backup=True) -> str:
    device_uuid = str(uuid4())
    device_id = device_id or f"pi-{device_uuid}"
    if not valid_device_id(device_id):
        raise ValueError("Недопустимый ID устройства")
    # Создаём исключительно новый комплект, не заменяя файлы существующего владельца.
    output.mkdir(mode=0o700)
    try:
        device = output / "device"
        device.mkdir(mode=0o700)
        key = device / "key.pem"
        cert = device / "cert.pem"
        fingerprint = generate_certificate(cert, key)
        code = f"{secrets.randbelow(100_000_000):08d}"
        seed = secrets.token_hex(32)
        owner_secret = Identity.owner_from_seed(seed)
        public = {"device_uuid": device_uuid, "device_id": device_id}
        write_json(
            device / "identity.json",
            {
                **public,
                "owner_hash": secret_hash(owner_secret),
                "owner_seed": seed,
                "pairing_key": password_key(code, device_uuid).hex(),
            },
        )
        if backup:
            write_json(
                output / "owner.json",
                {
                    "version": 1,
                    **public,
                    "fingerprint": fingerprint,
                    "owner_secret": owner_secret,
                },
            )
        return code
    except BaseException:
        shutil.rmtree(output)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Новая папка для комплекта")
    parser.add_argument("--device-id", help="ID телеметрии; по умолчанию pi-<уникальный UUID>")
    args = parser.parse_args(argv)
    try:
        code = provision(args.output, args.device_id)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Не удалось подготовить прибор: {error}\n")
    print(f"Для Raspberry Pi: {args.output / 'device'}\nКод сопряжения: {code}")


if __name__ == "__main__":
    main()
