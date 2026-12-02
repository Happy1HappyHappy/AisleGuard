"""Floor plan layer API (docs/interfaces.md §3.8)."""

from __future__ import annotations

import io
import math

from PIL import Image

from test_api import setup, upload_map  # noqa: F401

DXF = b"""0
SECTION
2
HEADER
9
$INSUNITS
70
4
0
ENDSEC
0
SECTION
2
ENTITIES
0
LINE
8
WALLS
10
0.0
20
0.0
11
5000.0
21
0.0
0
ENDSEC
0
EOF
"""

SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"><rect width="100" height="50"/></svg>'


def png_bytes() -> bytes:
    out = io.BytesIO()
    Image.new("L", (40, 20), 255).save(out, format="PNG")
    return out.getvalue()


def test_upload_align_replace_delete(setup):  # noqa: F811
    client, _, _ = setup
    meta = upload_map(client)
    base = f"/api/maps/{meta['id']}/floorplan"
    assert client.get(base).status_code == 404

    r = client.put(base, files={"file": ("plan.dxf", DXF, "application/dxf")})
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["kind"] == "dxf" and plan["filename"] == "plan.dxf"
    assert plan["transform"] is None and plan["opacity"] == 0.7
    raw = client.get(plan["file_url"])
    assert raw.status_code == 200 and raw.content == DXF
    assert "default-src 'none'" in raw.headers["content-security-policy"]

    transform = {"scale": 0.001, "rotation": math.pi / 2, "tx": 1.5, "ty": -2.0}
    r = client.patch(base, json={"transform": transform})
    assert r.status_code == 200 and r.json()["transform"] == transform
    r = client.patch(base, json={"opacity": 0.4})
    assert r.json()["opacity"] == 0.4 and r.json()["transform"] == transform  # untouched
    assert client.patch(base, json={"transform": {**transform, "scale": 0}}).status_code == 422
    assert client.patch(base, json={"opacity": 2}).status_code == 422

    # Replacing the file resets the alignment and removes the old file.
    r = client.put(base, files={"file": ("plan.png", png_bytes(), "image/png")})
    assert r.status_code == 200 and r.json()["kind"] == "image" and r.json()["transform"] is None
    assert client.get(r.json()["file_url"]).headers["content-type"] == "image/png"

    assert client.delete(base).status_code == 204
    assert client.get(base).status_code == 404
    assert client.get(f"{base}/file").status_code == 404


def test_rejects_bad_files(setup):  # noqa: F811
    client, _, _ = setup
    meta = upload_map(client)
    base = f"/api/maps/{meta['id']}/floorplan"
    for name, data in [
        ("plan.dwg", b"AC1032 binary"),
        ("plan.dxf", b"AutoCAD Binary DXF\r\n\x1a\x00"),
        ("plan.dxf", b"hello"),
        ("plan.png", b"not a png"),
        ("plan.svg", b"<html></html>"),
        ("plan.png", b""),
    ]:
        r = client.put(base, files={"file": (name, data, "application/octet-stream")})
        assert r.status_code == 400, (name, r.text)
    assert client.put(base, files={"file": ("plan.svg", SVG, "image/svg+xml")}).status_code == 200
    assert client.put("/api/maps/999/floorplan", files={"file": ("plan.svg", SVG, "image/svg+xml")}).status_code == 404


def test_deleting_the_map_deletes_the_plan(setup):  # noqa: F811
    client, _, app = setup
    meta = upload_map(client)
    base = f"/api/maps/{meta['id']}/floorplan"
    client.put(base, files={"file": ("plan.svg", SVG, "image/svg+xml")})
    services = app.state.services
    assert (services.settings.maps_dir / str(meta["id"]) / "floorplan.svg").is_file()
    assert client.delete(f"/api/maps/{meta['id']}").status_code == 204
    assert services.db.query("SELECT * FROM floorplans") == []
    assert not (services.settings.maps_dir / str(meta["id"])).exists()
