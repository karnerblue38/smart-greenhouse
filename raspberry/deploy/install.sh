#!/bin/sh
# На Raspberry Pi OS, при подготовке контроллера: sudo sh install.sh /path/to/kit/device
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Запустите установщик от root" >&2; exit 1; }
requirements=requirements.txt
if [ "${1:-}" = "--without-dht" ]; then
    echo "Параметр --without-dht устарел. Оба датчика используют GPIO Zero." >&2
    shift
fi
[ "$#" -eq 1 ] || { echo "install.sh [--without-dht] /path/to/device" >&2; exit 2; }
python3 -c 'from importlib.util import find_spec; raise SystemExit(not (find_spec("RPi") and find_spec("RPi.GPIO")))' || {
    echo "Для фабрики rpigpio на Raspberry Pi 3 установите python3-rpi.gpio" >&2; exit 2;
}
src=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
identity=$(CDPATH= cd -- "$1" && pwd)
app=/opt/greenhouse-pi
etc=/etc/greenhouse-pi

for path in identity.json cert.pem key.pem; do
    test -f "$identity/$path" || { echo "В комплекте отсутствует $path" >&2; exit 2; }
done
PYTHONPATH="$src" python3 -c 'from pathlib import Path; import sys; from raspberry.identity import Identity; Identity.load(Path(sys.argv[1]))' "$identity"
if test -e "$etc/device"; then
    for path in identity.json cert.pem key.pem; do
        cmp -s "$identity/$path" "$etc/device/$path" || {
            echo "На Pi уже установлен другой комплект реквизитов" >&2; exit 1;
        }
    done
fi
getent group gpio >/dev/null && getent group spi >/dev/null || {
    echo "Проверьте группы gpio и spi в Raspberry Pi OS" >&2; exit 1;
}
getent passwd greenhouse-pi >/dev/null || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin greenhouse-pi
install -d -m 755 "$app" "$app/raspberry" "$app/greenhouse_net"
install -d -m 750 -o root -g greenhouse-pi "$etc"
install -m 644 "$src"/raspberry/*.py "$app/raspberry/"
install -m 644 "$src"/greenhouse_net/*.py "$app/greenhouse_net/"
python3 -m venv --system-site-packages "$app/.venv"
# Raspberry Pi OS armhf: готовые колёса для нативных зависимостей.
# Разрядность пользовательской системы определяется dpkg даже с 64-битным ядром.
set -- --prefer-binary --no-cache-dir
if [ "$(dpkg --print-architecture)" = armhf ]; then
    set -- "$@" --extra-index-url https://www.piwheels.org/simple
fi
MAKEFLAGS=-j1 CMAKE_BUILD_PARALLEL_LEVEL=1 "$app/.venv/bin/python" -m pip install "$@" -r "$src/raspberry/$requirements"
if ! test -d "$etc/device"; then
    prepared=$(mktemp -d "$etc/.identity-XXXXXXXX")
    trap 'rm -rf -- "$prepared"' EXIT HUP INT TERM
    chown root:greenhouse-pi "$prepared"
    chmod 750 "$prepared"
    for path in identity.json cert.pem key.pem; do
        install -m 640 -o root -g greenhouse-pi "$identity/$path" "$prepared/$path"
    done
    mv "$prepared" "$etc/device"
    trap - EXIT HUP INT TERM
fi
if ! test -e "$etc/config.toml"; then
    install -m 640 -o root -g greenhouse-pi "$src/raspberry/deploy/config.toml" "$etc/config.toml"
fi
(cd "$app" && "$app/.venv/bin/python" -B -m raspberry --config "$etc/config.toml" --check-config)
install -m 644 "$src/raspberry/deploy/greenhouse-pi.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable greenhouse-pi.service
systemctl restart greenhouse-pi.service
