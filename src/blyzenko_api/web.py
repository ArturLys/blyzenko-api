"""Ultra-lightweight (~25 MB RAM) bare-bones HTTP HTML frontend for Blyzenko."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from .client import BlyzenkoClient
from .exceptions import BlyzenkoError
from .render import (
    categories_to_html,
    json_pre_html,
    product_to_html,
    products_to_html,
    stores_to_html,
)


def make_handler(client: BlyzenkoClient, default_store_id: str | None = None) -> type[BaseHTTPRequestHandler]:
    """Create a bare-bones HTML request handler backed by BlyzenkoClient."""

    class BlyzenkoHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_html(self, html_doc: str, status: int = HTTPStatus.OK) -> None:
            body = html_doc.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            sid = (qs.get("store_id") or [default_store_id])[0]
            try:
                if parsed.path == "/":
                    cat = client.get_store_catalog(sid)
                    self._send_html(categories_to_html(cat.groups, store=cat.store))
                elif parsed.path == "/search":
                    q = (qs.get("q") or [""])[0]
                    limit = int((qs.get("limit") or ["40"])[0])
                    cat = client.get_store_catalog(sid)
                    items = client.search_products(q, store_id=sid, limit=limit)
                    self._send_html(products_to_html(items, title=f"Search: {q}", query=q, store=cat.store))
                elif parsed.path == "/promos":
                    cat = client.get_store_catalog(sid)
                    items = client.get_promo_products(store_id=sid, limit=60)
                    self._send_html(products_to_html(items, title="Blyzenko Promos", store=cat.store))
                elif parsed.path.startswith("/category/"):
                    cid = unquote(parsed.path.split("/category/", 1)[1])
                    cat = client.get_store_catalog(sid)
                    items = client.search_products("", store_id=sid, category_id=cid, limit=80)
                    self._send_html(products_to_html(items, title=f"Category {cid}", store=cat.store))
                elif parsed.path.startswith("/product/"):
                    pid = unquote(parsed.path.split("/product/", 1)[1])
                    prod = client.get_product(pid, store_id=sid)
                    if not prod:
                        self._send_html(json_pre_html("Not Found", {"productId": pid}), HTTPStatus.NOT_FOUND)
                        return
                    self._send_html(product_to_html(prod))
                elif parsed.path == "/stores":
                    stores = client.get_stores()
                    self._send_html(stores_to_html(stores))
                elif parsed.path == "/orders":
                    orders = [o.model_dump(mode="json") for o in client.get_orders()]
                    self._send_html(json_pre_html("Blyzenko Orders", orders))
                else:
                    self._send_html(json_pre_html("Not Found", {"path": parsed.path}), HTTPStatus.NOT_FOUND)
            except BlyzenkoError as exc:
                self._send_html(json_pre_html("Blyzenko Error", {"error": str(exc)}), HTTPStatus.BAD_REQUEST)

    return BlyzenkoHandler


def serve_html(
    host: str = "127.0.0.1",
    port: int = 8761,
    store_id: str | None = None,
) -> None:
    """Run lightweight local HTTP HTML UI for Blyzenko."""
    client = BlyzenkoClient(store_id=store_id)
    server = ThreadingHTTPServer((host, port), make_handler(client, store_id))
    print(f"Serving bare-bones Blyzenko HTML at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        client.close()
