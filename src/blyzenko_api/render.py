"""Bare-bones semantic HTML and compact Markdown renderers for Blyzenko entities."""

from __future__ import annotations

import html
import json
from typing import Any
from urllib.parse import quote_plus

from .models import GroupNode, OrderSummary, Product, Store


def _e(val: Any) -> str:
    return html.escape("" if val is None else str(val))


def _page(title: str, body: str, query: str = "") -> str:
    nav = (
        "<nav>"
        "<a href='/'>Home</a> | "
        "<a href='/promos'>Promos</a> | "
        "<a href='/stores'>Stores</a> | "
        "<a href='/orders'>Orders</a>"
        "</nav>"
        "<form action='/search' method='get'>"
        f"<input name='q' value='{_e(query)}' placeholder='Search Blyzenko...'>"
        "<button type='submit'>Search</button>"
        "</form><hr>"
    )
    return (
        "<!DOCTYPE html><html lang='uk'><head><meta charset='utf-8'>"
        f"<title>{_e(title)}</title></head><body>"
        f"<h1>{_e(title)}</h1>{nav}{body}</body></html>"
    )


def _fmt_price(p: Product) -> str:
    eff = p.effective_price
    if eff is None:
        return "—"
    reg = p.regular_step_price
    kg_note = f" [{p.price_per_kg:.2f}/kg]" if p.price_per_kg is not None else ""
    if p.discount_percent > 0 and reg:
        return f"{eff:.2f} UAH{kg_note} (was {reg:.2f}, -{p.discount_percent:.0f}%)"
    return f"{eff:.2f} UAH{kg_note}"


def products_to_markdown(products: list[Product], *, header: str = "") -> str:
    """Format products into token-efficient Markdown."""
    if not products:
        return f"{header}\n_No matching products found._".strip()
    lines: list[str] = []
    if header:
        lines.append(f"## {header}")
    for p in products:
        stock = f"qty:{p.availableQuantity}" if p.availableQuantity is not None else "in stock"
        unit = p.measurementUnit or ""
        brand = f" [{p.brandName}]" if p.brandName else ""
        lines.append(
            f"- **{p.name}**{brand} — {_fmt_price(p)} ({unit}, {stock}) `id:{p.productId}`"
        )
    return "\n".join(lines)


def products_to_html(
    products: list[Product],
    *,
    title: str = "Blyzenko Catalog",
    query: str = "",
    store: Store | None = None,
) -> str:
    """Render bare-bones semantic HTML table for products."""
    meta = ""
    if store:
        meta = f"<p>Store #{_e(store.shopNumber or store.resolved_id)}: {_e(store.address)}</p>"
    if not products:
        return _page(title, f"{meta}<p>No matching products.</p>", query=query)

    rows = []
    for p in products:
        pid_q = quote_plus(p.productId)
        rows.append(
            "<tr>"
            f"<td><a href='/product/{pid_q}'>{_e(p.name)}</a></td>"
            f"<td>{_e(p.brandName or '—')}</td>"
            f"<td>{_e(_fmt_price(p))}</td>"
            f"<td>{_e(p.availableQuantity)} {_e(p.measurementUnit or '')}</td>"
            f"<td><code>{_e(p.productId)}</code></td>"
            "</tr>"
        )
    table = (
        f"{meta}<p>{len(products)} items</p>"
        "<table><thead><tr><th>Name</th><th>Brand</th><th>Price</th><th>Stock</th><th>ID</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>"
    )
    return _page(title, table, query=query)


def categories_to_markdown(groups: list[GroupNode]) -> str:
    """Render store aisle/category hierarchy as Markdown."""
    lines = ["## Blyzenko Categories"]
    for g in groups:
        lines.append(f"- **{g.name}** (`groupId:{g.groupId}`, {g.product_count} items)")
        for c in g.categories:
            lines.append(f"  - {c.name} (`categoryId:{c.categoryId}`, {c.product_count} items)")
    return "\n".join(lines)


def categories_to_html(groups: list[GroupNode], store: Store | None = None) -> str:
    """Render bare-bones navigable HTML category index."""
    intro = (
        f"<p>Store #{_e(store.shopNumber or store.resolved_id)}: {_e(store.address)}</p>"
        if store
        else ""
    )
    parts = [intro, "<ul>"]
    for g in groups:
        parts.append(f"<li><b>{_e(g.name)}</b> ({g.product_count})<ul>")
        for c in g.categories:
            cid = quote_plus(c.categoryId)
            parts.append(
                f"<li><a href='/category/{cid}'>{_e(c.name)}</a> "
                f"({c.product_count}) <code>{_e(c.categoryId)}</code></li>"
            )
        parts.append("</ul></li>")
    parts.append("</ul>")
    return _page("Blyzenko Storefront", "".join(parts))


def product_to_html(p: Product) -> str:
    """Render single product details page in bare-bones HTML."""
    body = (
        f"<p><b>Price:</b> {_e(_fmt_price(p))}</p>"
        f"<p><b>Brand:</b> {_e(p.brandName or '—')} | <b>Country:</b> {_e(p.country or '—')}</p>"
        f"<p><b>Stock:</b> {_e(p.availableQuantity)} {_e(p.measurementUnit or '')}</p>"
        f"<p><b>Weight:</b> {_e(p.weightNetto or p.weight)} kg | "
        f"<b>Barcode:</b> <code>{_e(p.barCode or '—')}</code> | "
        f"<b>Product ID:</b> <code>{_e(p.productId)}</code></p>"
        f"<p>{_e(p.description or '')}</p>"
    )
    return _page(p.name or p.productId, body)


def stores_to_markdown(stores: list[Store]) -> str:
    """Render store list in compact Markdown."""
    if not stores:
        return "_No stores found._"
    lines = ["## Blyzenko Stores"]
    for s in stores:
        pickup = "pickup:yes" if s.isSelfPickupAvailable else "pickup:no"
        dist = f" ~{s.distance:.0f}m" if s.distance is not None else ""
        lines.append(
            f"- `id:{s.resolved_id}` (#{s.shopNumber or '?'}) **{s.address}** ({pickup}{dist})"
        )
    return "\n".join(lines)


def stores_to_html(stores: list[Store]) -> str:
    """Render bare-bones HTML store table."""
    if not stores:
        return _page("Blyzenko Stores", "<p>No stores returned.</p>")
    rows = [
        f"<tr><td><code>{_e(s.resolved_id)}</code></td><td>{_e(s.shopNumber)}</td>"
        f"<td>{_e(s.address)}</td><td>{_e(s.isSelfPickupAvailable)}</td>"
        f"<td>{_e(s.latitude)}, {_e(s.longitude)}</td></tr>"
        for s in stores
    ]
    return _page(
        "Blyzenko Stores",
        "<table><thead><tr><th>ID</th><th>#</th><th>Address</th><th>Self-Pickup</th><th>Coords</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table>",
    )


def orders_to_markdown(orders: list[OrderSummary]) -> str:
    """Render order history in compact Markdown."""
    if not orders:
        return "_No orders found._"
    lines = ["## Blyzenko Orders"]
    for o in orders:
        lines.append(
            f"- `id:{o.order_id}` status=`{o.status}` total={o.totalPrice} UAH "
            f"items={len(o.products)} date={o.createdAt or '?'}"
        )
    return "\n".join(lines)


def json_pre_html(title: str, data: Any) -> str:
    """Render arbitrary structured JSON safely in bare-bones HTML."""
    dumped = json.dumps(data, ensure_ascii=False, indent=2)
    return _page(title, f"<pre>{_e(dumped)}</pre>")
