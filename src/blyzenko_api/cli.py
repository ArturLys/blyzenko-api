"""CLI entrypoint for blyzenko-api."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .client import BlyzenkoClient
from .exceptions import BlyzenkoError
from .render import (
    categories_to_html,
    categories_to_markdown,
    orders_to_markdown,
    products_to_html,
    products_to_markdown,
    stores_to_html,
    stores_to_markdown,
)
from .session import SessionStore
from .web import serve_html


def _dump_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


def build_parser() -> argparse.ArgumentParser:
    """Build argument parser for the blyzenko CLI."""
    p = argparse.ArgumentParser(
        prog="blyzenko",
        description="Lightweight pure-HTTP CLI and bare-bones HTML browser for Blyzenko.",
    )
    p.add_argument("--store-id", help="Override default Blyzenko store ID")
    p.add_argument("--format", choices=["md", "html", "json"], default="md", help="Output format")

    sub = p.add_subparsers(dest="cmd", required=True)

    s_req = sub.add_parser("request-otp", help="Send SMS OTP login code to phone")
    s_req.add_argument("--phone", required=True, help="Phone number (+380XXXXXXXXX or 0XXXXXXXXX)")

    s_ver = sub.add_parser("verify-otp", help="Verify SMS OTP code and save token")
    s_ver.add_argument("--code", required=True, help="SMS verification code")
    s_ver.add_argument("--phone", help="Optional phone override (uses saved pending phone if omitted)")
    s_ver.add_argument("--password", help="Optional store account password")

    s_login = sub.add_parser("login", help="Interactive phone + SMS OTP login")
    s_login.add_argument("--phone", help="Phone number (+380XXXXXXXXX or 0XXXXXXXXX)")

    sub.add_parser("status", help="Show local session status and verify token live")

    s_pin = sub.add_parser("set-store", help="Save default store_id locally")
    s_pin.add_argument("store_id", help="Blyzenko store ID")

    s_cats = sub.add_parser("categories", help="List store category hierarchy")
    s_cats.add_argument("--store-id", dest="cmd_store_id")

    s_search = sub.add_parser("search", help="Search catalog items")
    s_search.add_argument("query", nargs="?", default="", help="Search query")
    s_search.add_argument("--category-id", help="Filter by category/group ID")
    s_search.add_argument("--promo", action="store_true", help="Only discounted items")
    s_search.add_argument("--limit", type=int, default=20)

    s_promos = sub.add_parser("promos", help="List discounted items sorted by percent off")
    s_promos.add_argument("--limit", type=int, default=30)

    s_bar = sub.add_parser("barcode", help="Resolve product by EAN barcode")
    s_bar.add_argument("code")

    s_stores = sub.add_parser("stores", help="List stores (requires login)")
    s_stores.add_argument("--lat", type=float, help="Optional latitude for radius search")
    s_stores.add_argument("--lng", type=float, help="Optional longitude for radius search")
    s_stores.add_argument("--self-pickup", action="store_true", help="List only self-pickup stores")

    sub.add_parser("orders", help="List recent orders (requires login)")

    s_srv = sub.add_parser("serve", help="Start tiny bare-bones HTML server (~25 MB RAM)")
    s_srv.add_argument("--host", default="127.0.0.1")
    s_srv.add_argument("--port", type=int, default=8761)
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if args.cmd == "serve":
        serve_html(host=args.host, port=args.port, store_id=args.store_id)
        return 0

    try:
        with BlyzenkoClient(store_id=args.store_id) as client:
            if args.cmd == "request-otp":
                res = client.request_otp(args.phone)
                print(_dump_json(res.model_dump(mode="json")))
            elif args.cmd == "verify-otp":
                sess = client.verify_otp(args.code, phone=args.phone, password=args.password)
                print(
                    _dump_json(
                        {
                            "authenticated": sess.is_authenticated,
                            "phone": sess.phone,
                            "store_id": sess.store_id,
                            "session_file": str(client.session_store.path),
                        }
                    )
                )
            elif args.cmd == "login":
                phone = args.phone or input("Phone (+380XXXXXXXXX): ").strip()
                req = client.request_otp(phone)
                print(f"OTP sent to {req.phone} (exists={req.exists}).")
                code = input("Enter SMS code: ").strip()
                sess = client.verify_otp(code, phone=req.phone)
                print(f"Logged in. Token saved to {client.session_store.path} (auth={sess.is_authenticated}).")
            elif args.cmd == "status":
                info: dict[str, Any] = {
                    "session_file": str(client.session_store.path),
                    "authenticated": client.session.is_authenticated,
                    "phone": client.session.phone,
                    "store_id": client.session.store_id,
                }
                if client.session.is_authenticated:
                    info["live_status"] = client.auth_status()
                print(_dump_json(info))
            elif args.cmd == "set-store":
                store_mgr = SessionStore()
                sess = store_mgr.load()
                sess.store_id = str(args.store_id)
                path = store_mgr.save(sess)
                print(f"Saved default store_id={sess.store_id} to {path}")
            elif args.cmd == "categories":
                cat = client.get_store_catalog(args.cmd_store_id or args.store_id)
                if args.format == "json":
                    print(_dump_json([g.model_dump(mode="json") for g in cat.groups]))
                elif args.format == "html":
                    print(categories_to_html(cat.groups, store=cat.store))
                else:
                    print(categories_to_markdown(cat.groups))
            elif args.cmd == "search":
                cat = client.get_store_catalog()
                items = client.search_products(
                    args.query,
                    category_id=args.category_id,
                    promo_only=args.promo,
                    limit=args.limit,
                )
                if args.format == "json":
                    print(_dump_json([i.model_dump(mode="json") for i in items]))
                elif args.format == "html":
                    print(products_to_html(items, title=f"Search: {args.query}", query=args.query, store=cat.store))
                else:
                    print(products_to_markdown(items, header=f"Blyzenko Search: {args.query or 'all'}"))
            elif args.cmd == "promos":
                cat = client.get_store_catalog()
                items = client.get_promo_products(limit=args.limit)
                if args.format == "json":
                    print(_dump_json([i.model_dump(mode="json") for i in items]))
                elif args.format == "html":
                    print(products_to_html(items, title="Blyzenko Promos", store=cat.store))
                else:
                    print(products_to_markdown(items, header="Blyzenko Promos"))
            elif args.cmd == "barcode":
                item = client.get_product_by_barcode(args.code)
                if not item:
                    print(f"No product found for barcode {args.code}", file=sys.stderr)
                    return 1
                print(
                    _dump_json(item.model_dump(mode="json"))
                    if args.format == "json"
                    else products_to_markdown([item], header=f"Barcode {args.code}")
                )
            elif args.cmd == "stores":
                if args.self_pickup:
                    stores = client.get_self_pickup_stores()
                elif args.lat is not None and args.lng is not None:
                    stores = client.get_stores_in_radius(args.lat, args.lng)
                else:
                    stores = client.get_stores()
                if args.format == "json":
                    print(_dump_json([s.model_dump(mode="json") for s in stores]))
                elif args.format == "html":
                    print(stores_to_html(stores))
                else:
                    print(stores_to_markdown(stores))
            elif args.cmd == "orders":
                orders = client.get_orders()
                print(
                    _dump_json([o.model_dump(mode="json") for o in orders])
                    if args.format == "json"
                    else orders_to_markdown(orders)
                )
        return 0
    except (BlyzenkoError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
