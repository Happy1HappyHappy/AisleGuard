"""RosbridgeClient against a tiny rosbridge-protocol server."""

from __future__ import annotations

import asyncio
import json

from websockets.asyncio.server import serve

from app.rosbridge import BridgeUnavailable, RosbridgeClient


def test_client_advertises_subscribes_publishes_and_receives():
    async def scenario():
        received: list[dict] = []
        statuses: list[dict] = []
        connections: list[bool] = []
        got_command = asyncio.Event()

        async def handler(ws):
            async for raw in ws:
                msg = json.loads(raw)
                received.append(msg)
                if msg["op"] == "subscribe":
                    status = {"run_id": 1, "state": "navigating"}
                    await ws.send(json.dumps({"op": "publish", "topic": "/patrol/status",
                                              "msg": {"data": json.dumps(status)}}))
                    await ws.send(json.dumps({"op": "publish", "topic": "/patrol/status",
                                              "msg": {"data": "not json"}}))
                if msg["op"] == "publish":
                    got_command.set()

        async def on_status(payload):
            statuses.append(payload)

        async def on_connection(value):
            connections.append(value)

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = RosbridgeClient(f"ws://127.0.0.1:{port}", on_status, on_connection)
            try:
                await client.publish_command({"cmd": "start"})
                raise AssertionError("should not publish while disconnected")
            except BridgeUnavailable:
                pass
            await client.start()
            for _ in range(100):
                if client.connected and statuses:
                    break
                await asyncio.sleep(0.02)
            assert client.connected
            await client.publish_command({"cmd": "start", "run_id": 1})
            await asyncio.wait_for(got_command.wait(), 2)
            await client.stop()

        ops = [(m["op"], m["topic"]) for m in received]
        assert ops[:2] == [("advertise", "/patrol/command"), ("subscribe", "/patrol/status")]
        publish = [m for m in received if m["op"] == "publish"][0]
        assert json.loads(publish["msg"]["data"]) == {"cmd": "start", "run_id": 1}
        assert statuses == [{"run_id": 1, "state": "navigating"}]  # the non-JSON one is dropped
        assert connections[0] is True

    asyncio.run(scenario())
