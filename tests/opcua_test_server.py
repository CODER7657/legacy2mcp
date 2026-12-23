"""A small OPC UA server for the OPC UA adapter tests: asyncua's own server
on a localhost port, run on a background thread with its own event loop so
it outlives any one test's loop. Nothing here touches the network beyond
127.0.0.1."""

from __future__ import annotations

import asyncio
import datetime
import socket
import threading
from typing import Any

from asyncua import Server, ua
from asyncua.crypto.permission_rules import User, UserRole

NS_URI = "urn:legacy2mcp:test"


class _Users:
    def __init__(self, username: str, password: str):
        self.username = username
        self.password = password
        self.calls = 0

    def get_user(
        self, iserver: Any, username: Any = None, password: Any = None, certificate: Any = None
    ):
        self.calls += 1
        if username == self.username and password == self.password:
            return User(role=UserRole.User)
        return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class OpcUaTestServer:
    """Variables live in namespace 2 under string ids, e.g. ns=2;s=Boiler.Temperature."""

    def __init__(self, username: str | None = None, password: str | None = None):
        self.port = free_port()
        self.url = f"opc.tcp://127.0.0.1:{self.port}/test/"
        self._users = _Users(username, password) if username else None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._server: Server | None = None

    @property
    def sessions_opened(self) -> int:
        """How many sessions tried to log in (only counted with a username set)."""
        return self._users.calls if self._users else 0

    def start(self) -> OpcUaTestServer:
        self._thread.start()
        asyncio.run_coroutine_threadsafe(self._start(), self._loop).result(timeout=30)
        return self

    def stop(self) -> None:
        if self._server is not None:
            asyncio.run_coroutine_threadsafe(self._server.stop(), self._loop).result(timeout=30)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=10)
        self._loop.close()

    async def _start(self) -> None:
        server = Server(user_manager=self._users) if self._users else Server()
        await server.init()
        server.set_endpoint(self.url)
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        if self._users:
            server.set_security_IDs(["Username"])
        idx = await server.register_namespace(NS_URI)
        boiler = await server.nodes.objects.add_object(idx, "Boiler")

        async def var(name: str, value: Any, vtype: ua.VariantType | None = None):
            nid = ua.NodeId(f"Boiler.{name}", idx)
            return await boiler.add_variable(
                nid, name, ua.Variant(value, vtype) if vtype else value
            )

        await var("Temperature", 71.5, ua.VariantType.Double)
        await var("RawCounts", 1234, ua.VariantType.Int32)
        await var("Running", True, ua.VariantType.Boolean)
        await var("Recipe", "PVC-40", ua.VariantType.String)
        await var("Zones", [70.0, 72.5, 75.0], ua.VariantType.Double)
        await var("Label", ua.LocalizedText("Boiler one", "en"), ua.VariantType.LocalizedText)
        await var("Blob", b"\x01\x02\x03", ua.VariantType.ByteString)
        await var(
            "LastService",
            datetime.datetime(2026, 11, 2, 8, 30, tzinfo=datetime.timezone.utc),
            ua.VariantType.DateTime,
        )
        broken = await var("Pressure", 0.0, ua.VariantType.Double)
        await broken.write_value(
            ua.DataValue(
                ua.Variant(0.0, ua.VariantType.Double),
                StatusCode_=ua.StatusCode(ua.StatusCodes.BadSensorFailure),
            )
        )
        await server.start()
        self._server = server
