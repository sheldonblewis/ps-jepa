"""A local, read-only dashboard over a twin.

    python -m mm ui build/paint.db      # http://127.0.0.1:8321

The front page (`mm/ui/index.html`) is a map of where the company's money sits, month by month:
with which supplier, in which material, in which product. `/tables` is the same twin as tables and
charts. Both are static files; everything they show comes from the same `Twin` methods the tools
use, through the JSON endpoints below. Nothing here writes to the twin.
"""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from mm.twin import Twin

UI = Path(__file__).parent / "ui"
PAGES = {"/": "index.html", "/tables": "tables.html"}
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


def flows(twin: Twin) -> dict[str, Any]:
    """Money at each month end by supplier, material and product, and the links between them.

    Each month's arrays line up with `suppliers`, `materials` and `products`. A material's
    supplier is given per month, since it can change.
    """
    db = twin.db
    months = [m for (m,) in db.execute("SELECT id FROM period ORDER BY id DESC LIMIT ?", (MONTHS,))][::-1]
    suppliers = [s for (s,) in db.execute("SELECT id FROM supplier ORDER BY id")]
    materials = [m for (m,) in db.execute("SELECT id FROM material ORDER BY id")]
    products = [p for (p,) in db.execute("SELECT id FROM sku ORDER BY id")]
    supplier_at = {s: i for i, s in enumerate(suppliers)}
    material_at = {m: i for i, m in enumerate(materials)}
    product_at = {p: i for i, p in enumerate(products)}

    by_month: dict[str, dict[str, list]] = {
        month: {
            "on_order": [0.0] * len(suppliers),
            "material_value": [0.0] * len(materials),
            "material_supplier": [-1] * len(materials),
            "material_cost": [0.0] * len(materials),
            "material_low_days": [0] * len(materials),
            "product_value": [0.0] * len(products),
            "product_output": [0.0] * len(products),
        }
        for month in months
    }
    since = (months[0],)
    for month, supplier, value in db.execute(
        "SELECT period, supplier, open_value FROM supplier_period WHERE period >= ?", since
    ):
        by_month[month]["on_order"][supplier_at[supplier]] = round(value, 2)
    for month, material, supplier, on_hand, cost, low in db.execute(
        "SELECT period, material, supplier, on_hand, unit_cost, low_days FROM material_period WHERE period >= ?", since
    ):
        row, i = by_month[month], material_at[material]
        row["material_value"][i] = round(max(on_hand, 0.0) * cost, 2)
        row["material_supplier"][i] = supplier_at.get(supplier, -1)
        row["material_cost"][i] = cost
        row["material_low_days"][i] = low
    for month, sku, value, output in db.execute(
        "SELECT p.period, p.sku, (p.made - p.delivered - b.factory_low - b.storage_low) * p.unit_value, p.production "
        "FROM product_period p JOIN balance b ON b.sku = p.sku WHERE p.period >= ?",
        since,
    ):
        by_month[month]["product_value"][product_at[sku]] = round(max(value, 0.0), 2)
        by_month[month]["product_output"][product_at[sku]] = output
    return {
        "source": twin.meta("source"),
        "through": twin.meta("as_of"),
        "months": months,
        "suppliers": suppliers,
        "materials": materials,
        "products": products,
        "recipe": [
            [product_at[p], material_at[m], qty] for p, m, qty in db.execute("SELECT sku, material, qty FROM bom")
        ],
        "by_month": by_month,
    }


ROUTES = {
    "/api/overview": overview,
    "/api/product": product,
    "/api/supplier": supplier,
    "/api/material": material,
    "/api/allocation": allocation,
    "/api/flows": flows,
}


def respond(twin: Twin, url: str) -> tuple[int, str, bytes]:
    """Status, content type and body for a GET of `url`."""
    parsed = urlparse(url)
    if parsed.path in PAGES:
        return 200, "text/html; charset=utf-8", (UI / PAGES[parsed.path]).read_bytes()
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
