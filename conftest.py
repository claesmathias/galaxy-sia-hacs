"""All automated suites are offline; allow only loopback TCP/UDP fixtures."""

import ipaddress
import socket

import pytest


def _local(address):
    if not isinstance(address, tuple):
        return True  # Unix-domain sockets used by the local runtime.
    host = address[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def forbid_external_network(monkeypatch):
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex
    original_sendto = socket.socket.sendto
    original_resolve = socket.getaddrinfo

    def connect(sock, address):
        if not _local(address):
            raise AssertionError("Offline tests cannot connect to external hosts")
        return original_connect(sock, address)

    def connect_ex(sock, address):
        if not _local(address):
            raise AssertionError("Offline tests cannot connect to external hosts")
        return original_connect_ex(sock, address)

    def sendto(sock, data, *args):
        if args and not _local(args[-1]):
            raise AssertionError("Offline tests cannot send to external hosts")
        return original_sendto(sock, data, *args)

    def resolve(host, port, *args, **kwargs):
        if host is not None and not _local((host, port)):
            raise AssertionError("Offline tests cannot resolve external hosts")
        return original_resolve(host, port, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", sendto)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
