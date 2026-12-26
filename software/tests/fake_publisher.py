# SPDX-License-Identifier: MIT
"""A publisher's host on this computer, over HTTPS (aiohttp): what the robot's update
channels are read from, with certificates of a test's own authority (cryptography)."""

from __future__ import annotations

import datetime
import inspect
import ipaddress
import ssl
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

HOST = "127.0.0.1"
DAY = datetime.timedelta(days=1)

Answer = Callable[[web.Request], web.StreamResponse | Awaitable[web.StreamResponse]]


class Authority:
    """A certificate authority, whose files go in ``folder``. It has every extension that
    a strict check wants, as Python's default is from 3.13 (``ssl``,
    ``VERIFY_X509_STRICT``)."""

    def __init__(self, folder: Path, name: str = "Test authority") -> None:
        self.folder = folder
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.name = _name(name)
        identifier = x509.SubjectKeyIdentifier.from_public_key(self.key.public_key())
        self.certificate = (
            _certificate(self.name, self.name, self.key)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(_usage(signs_certificates=True), critical=True)
            .add_extension(identifier, critical=False)
            .sign(self.key, hashes.SHA256())
        )
        self.path = folder / f"{name}.pem"
        self.path.write_bytes(self.certificate.public_bytes(serialization.Encoding.PEM))

    def trust(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """What opens a TLS context from here on trusts this authority: OpenSSL reads the
        system's authorities from the file that ``SSL_CERT_FILE`` names."""
        monkeypatch.setenv("SSL_CERT_FILE", str(self.path))

    def server(self, host: str = HOST, *, ended: bool = False) -> ssl.SSLContext:
        """The TLS context of a server whose certificate is for ``host``, an address or a
        name; past its last day if ``ended``."""
        key = ec.generate_private_key(ec.SECP256R1())
        try:
            named: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(host))
        except ValueError:
            named = x509.DNSName(host)
        issuer = x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key())
        certificate = (
            _certificate(_name(host), self.name, key, days=-1 if ended else 1)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(_usage(signs_certificates=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([named]), critical=False)
            .add_extension(issuer, critical=False)
            .sign(self.key, hashes.SHA256())
        )
        path = self.folder / "server.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            + certificate.public_bytes(serialization.Encoding.PEM)
        )
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(path)
        return context


class FakePublisher:
    """A host that answers over HTTPS with ``tls``, and without TLS on a port of its own.

    - ``answers``, by path, say what it answers: each takes the request, and gives a
      response, or one awaited. Any other path is ``404``;
    - ``requests`` keeps the path and the headers of each request that reached it, and
      ``plain`` the paths of those that came without TLS.
    """

    def __init__(self, tls: ssl.SSLContext) -> None:
        self.tls = tls
        self.answers: dict[str, Answer] = {}
        self.requests: list[tuple[str, Mapping[str, str]]] = []
        self.plain: list[str] = []
        self.url = ""  # its address over HTTPS, and without TLS
        self.plain_url = ""
        self._runner: web.AppRunner | None = None

    async def __aenter__(self) -> FakePublisher:
        app = web.Application()
        app.router.add_get("/{path:.*}", self._answer)
        # A test that ends leaves no answer to wait for, nor does a robot that goes.
        self._runner = web.AppRunner(
            app, access_log=None, handler_cancellation=True, shutdown_timeout=0.0
        )
        await self._runner.setup()
        await web.TCPSite(self._runner, HOST, 0, ssl_context=self.tls).start()
        await web.TCPSite(self._runner, HOST, 0).start()
        secure, plain = (address[1] for address in self._runner.addresses)
        self.url, self.plain_url = f"https://{HOST}:{secure}", f"http://{HOST}:{plain}"
        return self

    async def __aexit__(self, *_: object) -> None:
        assert self._runner is not None
        await self._runner.cleanup()

    async def _answer(self, request: web.Request) -> web.StreamResponse:
        self.requests.append((request.path, dict(request.headers)))
        if not request.secure:
            self.plain.append(request.path)
        answer = self.answers.get(request.path)
        if answer is None:
            return web.Response(status=404)
        given = answer(request)
        return await given if inspect.isawaitable(given) else given


def _name(name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])


def _certificate(
    subject: x509.Name, issuer: x509.Name, key: ec.EllipticCurvePrivateKey, days: int = 1
) -> x509.CertificateBuilder:
    """A certificate for ``key``, whose last day is ``days`` from now."""
    now = datetime.datetime.now(datetime.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - 3 * DAY)
        .not_valid_after(now + days * DAY)
    )


def _usage(*, signs_certificates: bool) -> x509.KeyUsage:
    return x509.KeyUsage(
        digital_signature=not signs_certificates,
        content_commitment=False,
        key_encipherment=False,
        data_encipherment=False,
        key_agreement=False,
        key_cert_sign=signs_certificates,
        crl_sign=signs_certificates,
        encipher_only=False,
        decipher_only=False,
    )
