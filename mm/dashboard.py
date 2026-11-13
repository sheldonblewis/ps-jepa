"""A local, read-only page of tables and charts over a twin.

    python -m mm ui build/paint.db      # http://127.0.0.1:8321

The page is one static file (`mm/ui/index.html`); everything it shows comes from the same `Twin`
methods the tools use, through the JSON endpoints below. Nothing here writes to the twin.
"""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from mm.twin import Twin

PAGE = Path(__file__).parent / "ui" / "index.html"
PORT = 8321
LISTED = 200
MONTHS = 36

SUPPLIERS = """
SELECT s.id AS supplier, s.spend_area, s.orders_received,
       CASE WHEN s.orders_received THEN 1.0 * s.orders_late / s.orders_received END AS share_late,
       CASE WHEN s.orders_late THEN s.days_late / s.orders_late END AS avg_days_late_when_late,
       COUNT(o.reference) AS open_orders, COALESCE(SUM(o.promised < :today), 0) AS overdue_orders
FROM supplier s LEFT JOIN purchase_order o ON o.supplier = s.id AND o.received IS NULL
GROUP BY s.id ORDER BY overdue_orders DESC, share_late DESC
"""


def overview(twin: Twin) -> dict[str, Any]:
    today = twin.meta("as_of")
    products = [twin._report(p) | {"group": p["grp"]} for p in twin._everything()]
    products.sort(key=lambda p: (p["days_of_cover"] is None, p["days_of_cover"] or 0))
    company = twin.history("company", months=MONTHS)
    supplied = bool(twin.db.execute("SELECT EXISTS (SELECT 1 FROM material)").fetchone()[0])
    return {
        "source": twin.meta("source"),
        "from": twin.meta("history_start"),
        "through": today,
        "products": products[:LISTED],
        "product_count": len(products),
        "months": company["months"],
        "shortages": company["shortages"][-LISTED:],
        "changes": twin.changes(company["months"][0]["month"] + "-01"),
        "capital": twin.capital() if supplied else None,
        "suppliers": [dict(r) for r in twin.db.execute(SUPPLIERS, {"today": today})],
        "data_issues": twin.overview()["data_issues"],
    }


def product(twin: Twin, id: str, on: str = "") -> dict[str, Any]:
    materials = twin.db.execute("SELECT material FROM bom WHERE sku = ? ORDER BY material", (id,)).fetchall()
    return {
        "position": twin.position(id, on or None),
        "history": twin.history("product", id, MONTHS),
        "projection": twin.project(id, 30),
        "materials": [twin.material(m) for (m,) in materials],
    }


def supplier(twin: Twin, id: str, delay: str = "0") -> dict[str, Any]:
    return {
        "supplier": twin.supplier(id),
        "history": twin.history("supplier", id, MONTHS),
        "delay": twin.supplier_delay(id, int(delay)) if int(delay) else None,
    }


def material(twin: Twin, id: str) -> dict[str, Any]:
    return {"material": twin.material(id), "history": twin.history("material", id, MONTHS)}


def allocation(twin: Twin, month: str = "") -> dict[str, Any]:
    return twin.allocation(month or None)


ROUTES = {
    "/api/overview": overview,
    "/api/product": product,
    "/api/supplier": supplier,
    "/api/material": material,
    "/api/allocation": allocation,
}


def respond(twin: Twin, url: str) -> tuple[int, str, bytes]:
    """Status, content type and body for a GET of `url`."""
    parsed = urlparse(url)
    if parsed.path == "/":
        return 200, "text/html; charset=utf-8", PAGE.read_bytes()
    if parsed.path not in ROUTES:
        return 404, "application/json", b'{"error": "not found"}'
    args = {key: values[0] for key, values in parse_qs(parsed.query).items()}
    try:
        body = ROUTES[parsed.path](twin, **args)
    except (KeyError, ValueError, TypeError) as e:
        return 400, "application/json", json.dumps({"error": str(e)}).encode()
    return 200, "application/json", json.dumps(body, default=str).encode()


def main(path: Path | str, port: int = PORT) -> None:
    twin = Twin(path)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status, kind, body = respond(twin, self.path)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            pass

    print(f"serving {path} at http://127.0.0.1:{port}")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
