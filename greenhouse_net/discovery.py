"""Локальное DNS-SD по IPv4. В TXT публикуются только открытые метаданные."""

import ipaddress
import logging
import re
import socket
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Event, Lock, Thread
from uuid import UUID

import ifaddr
from zeroconf import IPVersion, ServiceBrowser, ServiceInfo, ServiceListener, Zeroconf

log = logging.getLogger(__name__)
TYPES = {"device": "_gh-device._tcp.local.", "server": "_gh-server._tcp.local."}


@dataclass(frozen=True)
class Peer:
    uuid: str
    device_id: str
    host: str
    port: int


def _interfaces(selected):
    interfaces = {}
    for adapter in ifaddr.get_adapters():
        for addr in adapter.ips:
            if not isinstance(addr.ip, str):
                continue
            ip = ipaddress.IPv4Address(addr.ip)
            if selected is not None and addr.ip not in selected:
                continue
            if selected is None and ip.is_loopback:
                continue
            if not ip.is_unspecified and not ip.is_multicast:
                interfaces[addr.ip] = ipaddress.IPv4Network(
                    (addr.ip, addr.network_prefix), strict=False
                )
    return interfaces


class _Listener(ServiceListener):
    def __init__(self, owner, networks):
        self.owner = owner
        self.networks = networks

    def add_service(self, zc, type_, name):
        self.update_service(zc, type_, name)

    def update_service(self, zc, type_, name):
        info = zc.get_service_info(type_, name, timeout=1000)
        if not info or not 1 <= info.port <= 65535:
            self.remove_service(zc, type_, name)
            return
        try:
            if info.properties[b"v"] != b"1":
                raise ValueError
            uid = str(UUID(info.properties[b"id"].decode("ascii")))
            device_id = info.properties.get(b"device", b"").decode("ascii")
            if type_ == TYPES["device"] and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", device_id):
                raise ValueError
            # При нескольких интерфейсах выбираем достижимый адрес своей подсети.
            host = next(
                ip
                for ip in map(ipaddress.IPv4Address, info.parsed_addresses(IPVersion.V4Only))
                if not ip.is_multicast
                and not ip.is_unspecified
                and any(ip in net for net in self.networks)
            )
        except (KeyError, AttributeError, ValueError, StopIteration):
            self.remove_service(zc, type_, name)
            return
        with self.owner._lock:
            if name in self.owner._records or len(self.owner._records) < 128:
                self.owner._records[name] = Peer(uid, device_id, str(host), info.port)

    def remove_service(self, zc, type_, name):
        with self.owner._lock:
            self.owner._records.pop(name, None)


class Discovery:
    def __init__(self, kind, uuid, port, *, device_id="", interfaces=None):
        self.kind = kind
        self.service_type = TYPES[kind]
        self.browse_type = TYPES["device" if kind == "server" else "server"]
        self.uuid, self.port, self.device_id = str(UUID(str(uuid))), port, device_id
        self.interfaces = interfaces
        self._stop = Event()
        self._lock = Lock()
        self._records = {}
        self._worker = None

    def peers(self):
        with self._lock:
            return sorted(self._records.values(), key=lambda p: (p.device_id, p.uuid))

    def get(self, uuid):
        return next((p for p in self.peers() if p.uuid == str(uuid)), None)

    def start(self):
        if self._worker is not None:
            return
        self._stop.clear()
        self._worker = Thread(target=self._run, name="greenhouse-mdns", daemon=True)
        self._worker.start()

    def close(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join()
            self._worker = None

    def _run(self):
        while not self._stop.is_set():
            try:
                current = _interfaces(self.interfaces)
                if current:
                    self._browse(current)
                    continue
            except Exception:
                # Потеря интерфейса при отключении кабеля не останавливает сбор данных.
                log.warning("Сбой mDNS, повтор через 5 секунд", exc_info=True)
            self._stop.wait(5)

    def _browse(self, current):
        try:
            with ExitStack() as stack:
                zc = Zeroconf(interfaces=list(current), ip_version=IPVersion.V4Only)
                stack.callback(zc.close)
                props = {"id": self.uuid, "v": "1"}
                if self.kind == "device":
                    props["device"] = self.device_id
                info = ServiceInfo(
                    self.service_type,
                    f"{self.uuid}.{self.service_type}",
                    addresses=[socket.inet_aton(ip) for ip in current],
                    port=self.port,
                    properties=props,
                    server=f"gh-{self.uuid}.local.",
                    host_ttl=30,
                    other_ttl=30,
                )
                zc.register_service(info)
                stack.callback(zc.unregister_service, info)
                browser = ServiceBrowser(
                    zc, self.browse_type, listener=_Listener(self, tuple(current.values()))
                )
                stack.callback(browser.cancel)
                while not self._stop.wait(5):
                    if _interfaces(self.interfaces) != current:
                        break
        finally:
            with self._lock:
                self._records.clear()
