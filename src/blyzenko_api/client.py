"""Sync and async pure-HTTP clients for Blyzenko grocery delivery."""

from __future__ import annotations

import os
import time
from typing import Any

import httpx

from .exceptions import ApiResponseError, AuthRequiredError
from .models import (
    CartCalcItem,
    CategoryNode,
    GroupNode,
    OrderSummary,
    OtpRequestResult,
    Product,
    Store,
    StoreCatalog,
    merge_store_product,
)
from .session import BlyzenkoSession, SessionStore, normalize_phone

DEFAULT_BASE_URL = "https://delivery2.blyzenko.com.ua/api"
DEFAULT_GUEST_TOKEN = (
    "ssazjWwAWP5s9uxKsCIMb3KfgZcH3xcSmZgFRjR68tdwgVhuzf82MTLq00cqLidp"
)
DEFAULT_APP_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "okhttp/4.12.0",
}
DEFAULT_CANCEL_REASON_ID = "01a1818f-dc8a-72ab-acbd-9d0c7ed9bdbc"


class _BlyzenkoBase:
    """Shared request/response/catalog logic used by both sync and async clients."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        guest_token: str | None = None,
        token: str | None = None,
        store_id: str | None = None,
        session_store: SessionStore | None = None,
        catalog_ttl_seconds: float = 300.0,
        timeout: float = 25.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.guest_token = (
            guest_token
            or os.environ.get("BLYZENKO_GUEST_TOKEN")
            or DEFAULT_GUEST_TOKEN
        )
        self.session_store = session_store or SessionStore()
        self.session: BlyzenkoSession = self.session_store.load()
        if token:
            self.session.token = token
        if store_id:
            self.session.store_id = str(store_id)
        self.catalog_ttl_seconds = catalog_ttl_seconds
        self.timeout = timeout

        self._catalog_cache: dict[str, tuple[float, StoreCatalog]] = {}
        self._global_catalog_by_id: dict[str, dict[str, Any]] = {}
        self._barcode_index: dict[str, dict[str, Product]] = {}

    def _auth_headers(self, *, require_auth: bool = False, use_guest: bool = False) -> dict[str, str]:
        headers = dict(DEFAULT_APP_HEADERS)
        if use_guest:
            headers["x-guest-token"] = self.guest_token
        if require_auth:
            if not self.session.token:
                raise AuthRequiredError(
                    "Authentication required. Run 'blyzenko login --phone +380XXXXXXXXX' "
                    "or set BLYZENKO_TOKEN."
                )
            headers["Authorization"] = self.session.token
        elif self.session.token and not use_guest:
            headers["Authorization"] = self.session.token
        return headers

    @staticmethod
    def _parse_response(resp: httpx.Response) -> Any:
        try:
            data = resp.json()
        except ValueError:
            data = resp.text
        if resp.status_code >= 400:
            msg = (
                data.get("message")
                if isinstance(data, dict) and data.get("message")
                else resp.reason_phrase or str(data)[:200]
            )
            if isinstance(msg, list):
                msg = "; ".join(str(x) for x in msg)
            raise ApiResponseError(resp.status_code, str(msg), payload=data)
        return data

    def _index_global_catalog(self, catalog_list: list[dict[str, Any]]) -> None:
        for item in catalog_list:
            pid = item.get("productId")
            if pid:
                self._global_catalog_by_id[str(pid)] = item

    def _parse_catalog_payload(
        self,
        raw: dict[str, Any],
        cache_key: str,
    ) -> StoreCatalog:
        if "catalog" in raw and isinstance(raw["catalog"], list):
            self._index_global_catalog(raw["catalog"])

        store_raw = raw.get("storeCatalog") if isinstance(raw.get("storeCatalog"), dict) else raw
        raw_products = store_raw.get("products") or []
        merged_products = [
            merge_store_product(
                self._global_catalog_by_id.get(str(sp.get("productId", ""))),
                sp,
            )
            for sp in raw_products
            if isinstance(sp, dict) and sp.get("productId")
        ]

        store_meta = {k: v for k, v in store_raw.items() if k not in ("products", "groups")}
        store = Store.model_validate(store_meta)
        groups = [
            GroupNode.model_validate(g)
            for g in (store_raw.get("groups") or [])
            if isinstance(g, dict)
        ]
        parsed = StoreCatalog(
            store=store,
            catalogSyncId=raw.get("catalogSyncId") or store_raw.get("syncId"),
            groups=groups,
            products=merged_products,
        )

        self._catalog_cache[cache_key] = (time.monotonic(), parsed)
        b_idx: dict[str, Product] = {}
        for prod in merged_products:
            if prod.barCode:
                b_idx[prod.barCode.strip()] = prod
            for extra in prod.barCodes:
                if extra.barCode:
                    b_idx[extra.barCode.strip()] = prod
            if prod.weightBarCode:
                b_idx[prod.weightBarCode.strip()] = prod
        self._barcode_index[cache_key] = b_idx
        return parsed

    def _get_cached_catalog(self, cache_key: str, force_refresh: bool) -> StoreCatalog | None:
        if force_refresh:
            return None
        entry = self._catalog_cache.get(cache_key)
        if not entry:
            return None
        ts, cat = entry
        if time.monotonic() - ts > self.catalog_ttl_seconds:
            return None
        return cat

    def _resolve_store_id(self, store_id: str | None) -> str:
        sid = store_id or self.session.store_id
        if not sid:
            raise ValueError(
                "store_id is required when no default store is set in session or BLYZENKO_STORE_ID."
            )
        return str(sid)

    @staticmethod
    def _filter_and_score_products(
        products: list[Product],
        *,
        query: str = "",
        category_id: str | None = None,
        promo_only: bool = False,
        novelty_only: bool = False,
        in_stock_only: bool = True,
        limit: int = 25,
        offset: int = 0,
    ) -> list[Product]:
        q_norm = query.strip().lower()
        tokens = [t for t in q_norm.split() if t]
        scored: list[tuple[int, float, Product]] = []

        cat_norm = category_id.strip() if category_id else None
        for p in products:
            if in_stock_only and (not p.isAvailable or (p.availableQuantity is not None and p.availableQuantity <= 0)):
                continue
            if promo_only and p.discount_percent <= 0:
                continue
            if novelty_only and not p.isNovelty:
                continue
            if cat_norm:
                extra = p.model_extra or {}
                cat_match = (
                    p.categoryId == cat_norm
                    or p.groupId == cat_norm
                    or p.familyId == cat_norm
                    or extra.get("catalogCategoryId") == cat_norm
                    or extra.get("catalogGroupId") == cat_norm
                    or extra.get("catalogFamilyId") == cat_norm
                )
                if not cat_match:
                    continue

            if not tokens:
                scored.append((0, -p.discount_percent, p))
                continue

            name_l = p.name.lower()
            brand_l = (p.brandName or "").lower()
            desc_l = (p.description or "").lower()
            code_l = p.productId.lower()
            bar_l = (p.barCode or "").lower()
            haystack = f"{name_l} {brand_l} {code_l} {bar_l} {desc_l}"

            if not all(tok in haystack for tok in tokens):
                continue

            rank = 3
            if name_l.startswith(q_norm) or code_l == q_norm or bar_l == q_norm:
                rank = 0
            elif q_norm in name_l:
                rank = 1
            elif all(tok in name_l or tok in brand_l for tok in tokens):
                rank = 2
            scored.append((rank, -(p.discount_percent or 0.0), p))

        scored.sort(key=lambda row: (row[0], row[1], row[2].effective_price or 999999.0, row[2].name))
        return [row[2] for row in scored[offset : offset + limit]]

    def _save_otp_challenge(
        self,
        phone: str,
        res: Any,
        exists: bool | None = None,
    ) -> OtpRequestResult:
        raw = res if isinstance(res, dict) else {"result": res}
        self.session.phone = phone
        self.session.confirm_token = raw.get("token")
        self.session.is_store_confirm = bool(raw.get("isStore", False))
        if raw.get("deviceId"):
            self.session.device_id = str(raw["deviceId"])
        self.session_store.save(self.session)
        return OtpRequestResult(
            phone=phone,
            exists=exists,
            isStore=self.session.is_store_confirm,
            deviceId=self.session.device_id,
            raw=raw,
        )

    def _apply_login_result(self, phone: str, res: Any) -> BlyzenkoSession:
        raw = res if isinstance(res, dict) else {}
        token = raw.get("token")
        if not token:
            raise ApiResponseError(200, "No token returned by /auth/login-transition", payload=raw)
        self.session.token = str(token)
        self.session.phone = phone
        self.session.confirm_token = None
        if raw.get("deviceId"):
            self.session.device_id = str(raw["deviceId"])
        if isinstance(raw.get("user"), dict):
            self.session.user = raw["user"]
        if isinstance(raw.get("store"), dict):
            sid = raw["store"].get("storeId") or raw["store"].get("_id")
            if sid and not self.session.store_id:
                self.session.store_id = str(sid)
        self.session_store.save(self.session)
        return self.session

    @staticmethod
    def _build_calculate_payload(
        items: list[CartCalcItem | dict[str, Any]],
        store_id: str,
        delivery_action: str,
        bonuses_to_write_off: float | int,
    ) -> dict[str, Any]:
        norm_items = [
            (item if isinstance(item, CartCalcItem) else CartCalcItem.model_validate(item)).model_dump(exclude_none=True)
            for item in items
        ]
        return {
            "storeId": str(store_id),
            "deliveryAction": delivery_action,
            "bonusesToWriteOff": bonuses_to_write_off,
            "products": norm_items,
        }

    @staticmethod
    def build_order_payload(
        items: list[tuple[Product, float | int]],
        *,
        store_id: str,
        calc_response: dict[str, Any] | None = None,
        global_settings: dict[str, Any] | None = None,
        delivery: str = "self",
        payment: str = "cash",
        no_products: str = "offer",
        no_feedback: str = "cancel",
        bonuses_to_write_off: float | int = 0,
        comment: str = "",
        courier_comment: str | None = None,
        is_include_package: bool = True,
        address: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Build exact React Native app POST /orders payload for Blyzenko."""
        if not items:
            raise ValueError("Cannot build Blyzenko order payload from an empty basket.")
        if delivery not in ("self", "in-market", "courier"):
            raise ValueError(f"Unsupported delivery={delivery!r}. Expected 'self', 'in-market', or 'courier'.")
        if payment not in ("cash", "card"):
            raise ValueError(f"Unsupported payment={payment!r}. Expected 'cash' or 'card'.")
        if delivery == "courier" and payment == "cash":
            raise ValueError("Cash payment ('cash') is only available for pickup/in-market, not courier delivery.")
        if no_products not in ("phone", "offer", "skip"):
            raise ValueError(f"Unsupported no_products={no_products!r}. Expected 'phone', 'offer', or 'skip'.")
        if no_feedback not in ("cancel", "relative"):
            raise ValueError(f"Unsupported no_feedback={no_feedback!r}. Expected 'cancel' or 'relative'.")

        order_products: list[dict[str, Any]] = []
        calc_items: list[dict[str, Any]] = []
        total_weight = 0.0
        products_total = 0.0

        for prod, qty in items:
            q = float(qty)
            if q <= 0:
                raise ValueError(f"Quantity must be positive for {prod.productId} (got {qty!r}).")
            unit_price = prod.price if prod.price is not None else (prod.effective_price or 0.0)
            unit_price_f = round(float(unit_price), 4)
            unit_weight = prod.effective_weight
            line_sum = round(unit_price_f * q, 2)
            line_weight = round(unit_weight * q, 6)
            total_weight += line_weight
            products_total += line_sum
            order_products.append(
                {
                    "product": prod.store_mongo_id,
                    "productId": prod.productId,
                    "quantity": qty,
                    "name": prod.name,
                    "measurementUnit": prod.measurementUnit,
                    "pickQuantity": qty,
                    "totalWeight": line_weight,
                    "weight": unit_weight,
                    "sum": line_sum,
                    "price": unit_price_f,
                }
            )
            calc_items.append(
                CartCalcItem(
                    productId=prod.productId,
                    quantity=qty,
                    cashDeskId=prod.cashDeskId,
                    price=unit_price_f,
                    cashdeskDiscount=0,
                ).model_dump(exclude_none=True)
            )

        products_total = round(products_total, 2)
        calc = calc_response if isinstance(calc_response, dict) else {}
        discount = round(float(calc.get("DiscountAmount") or 0) / 100.0, 2)
        bonuses_discount = round(max(0.0, float(calc.get("BonusesPaidAmount") or 0)) / 100.0, 2)
        bonuses_accrued = round(float(calc.get("BonusesAccrued") or 0) / 100.0, 2)

        gs = global_settings if isinstance(global_settings, dict) else {}
        packaging = round(float(gs.get("packingPrice") or 0), 2)
        delivery_fee = round(float(gs.get("deliveryPrice") or 0), 2) if delivery == "courier" else 0.0
        total = round(max(0.0, products_total + packaging + delivery_fee - discount - bonuses_discount), 2)

        payload: dict[str, Any] = {
            "store": str(store_id),
            "loyalty": {
                "products": calc_items,
                "bonusesToWriteOff": float(bonuses_to_write_off),
            },
            "weight": round(total_weight, 6),
            "comment": comment,
            "isIncludePackage": bool(is_include_package),
            "price": {
                "products": products_total,
                "discount": discount,
                "bonusesDiscount": bonuses_discount,
                "total": total,
                "delivery": delivery_fee,
                "packaging": packaging,
                "odd": 0,
                "bonuses": bonuses_accrued,
            },
            "products": order_products,
            "actions": {
                "payment": payment,
                "noFeedback": no_feedback,
                "noProducts": no_products,
                "delivery": delivery,
            },
        }
        if delivery == "courier" and courier_comment and courier_comment.strip():
            payload["courierComment"] = courier_comment.strip()
        if delivery == "courier" and isinstance(address, dict):
            payload.update(address)
        return payload


class AsyncBlyzenkoClient(_BlyzenkoBase):
    """Asynchronous pure-HTTP client for Blyzenko."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> AsyncBlyzenkoClient:
        await self._ensure_client()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    async def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                follow_redirects=True,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the underlying httpx AsyncClient."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        require_auth: bool = False,
        use_guest: bool = False,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        client = await self._ensure_client()
        headers = self._auth_headers(require_auth=require_auth, use_guest=use_guest)
        resp = await client.request(
            method,
            path,
            headers=headers,
            params=params,
            json=json_body,
        )
        return self._parse_response(resp)

    # ---- Auth ----

    async def check_phone(self, phone: str) -> dict[str, Any]:
        """Check whether a phone number is registered with Blyzenko."""
        norm = normalize_phone(phone)
        data = await self._request("POST", "/auth/check-phone", json_body={"phone": norm})
        return data if isinstance(data, dict) else {"result": data}

    async def request_otp(self, phone: str) -> OtpRequestResult:
        """Send an SMS OTP code to the user's phone via POST /auth/confirm."""
        norm = normalize_phone(phone)
        exists_resp = await self.check_phone(norm)
        res = await self._request(
            "POST",
            "/auth/confirm",
            json_body={"phone": norm, "deviceId": self.session.device_id},
        )
        return self._save_otp_challenge(norm, res, exists=exists_resp.get("exists"))

    async def verify_otp(
        self,
        code: str | int,
        *,
        phone: str | None = None,
        password: str | None = None,
    ) -> BlyzenkoSession:
        """Verify SMS OTP via POST /auth/login-transition and save session token."""
        target_phone = normalize_phone(phone or self.session.phone or "")
        code_str = str(code).strip()
        confirm_val: int | str = int(code_str) if code_str.isdigit() else code_str
        payload: dict[str, Any] = {
            "phone": target_phone,
            "confirm": confirm_val,
            "deviceId": self.session.device_id,
        }
        if password is not None:
            payload["password"] = password
        res = await self._request("POST", "/auth/login-transition", json_body=payload)
        return self._apply_login_result(target_phone, res)

    async def auth_status(self) -> Any:
        """Return current user/auth status for stored token."""
        return await self._request("GET", "/auth/status", require_auth=True)

    async def logout(self) -> None:
        """Log out current session and clear local token."""
        if self.session.token:
            try:
                await self._request("POST", "/auth/logout", require_auth=True, json_body={})
            finally:
                self.session_store.clear()
                self.session = self.session_store.load()

    # ---- Catalog & Discovery ----

    async def get_guest_catalog(self, *, force_refresh: bool = False) -> StoreCatalog:
        """Fetch default public store + global catalog without login."""
        cached = self._get_cached_catalog("guest", force_refresh)
        if cached is not None:
            return cached
        raw = await self._request("GET", "/stores/guest-catalog-v2", use_guest=True)
        return self._parse_catalog_payload(raw, "guest")

    async def get_store_catalog(
        self,
        store_id: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> StoreCatalog:
        """Fetch store-specific catalog if store_id & auth exist, else guest catalog."""
        sid = store_id or self.session.store_id
        if not sid or not self.session.token:
            return await self.get_guest_catalog(force_refresh=force_refresh)
        cache_key = f"store:{sid}"
        cached = self._get_cached_catalog(cache_key, force_refresh)
        if cached is not None:
            return cached
        if not self._global_catalog_by_id:
            await self.get_guest_catalog()
        raw = await self._request("GET", f"/stores/{sid}/catalog", require_auth=True)
        return self._parse_catalog_payload(raw, cache_key)

    async def list_categories(self, store_id: str | None = None) -> list[GroupNode]:
        """Return store category hierarchy (groups -> categories -> families)."""
        cat = await self.get_store_catalog(store_id)
        return cat.groups

    async def search_products(
        self,
        query: str = "",
        *,
        store_id: str | None = None,
        category_id: str | None = None,
        promo_only: bool = False,
        novelty_only: bool = False,
        in_stock_only: bool = True,
        limit: int = 25,
        offset: int = 0,
    ) -> list[Product]:
        """Search and filter store products in memory from cached catalog."""
        cat = await self.get_store_catalog(store_id)
        return self._filter_and_score_products(
            cat.products,
            query=query,
            category_id=category_id,
            promo_only=promo_only,
            novelty_only=novelty_only,
            in_stock_only=in_stock_only,
            limit=limit,
            offset=offset,
        )

    async def get_promo_products(
        self,
        store_id: str | None = None,
        *,
        limit: int = 40,
        offset: int = 0,
    ) -> list[Product]:
        """Return currently discounted products sorted by highest percent off."""
        return await self.search_products(
            "",
            store_id=store_id,
            promo_only=True,
            in_stock_only=True,
            limit=limit,
            offset=offset,
        )

    async def get_product(self, product_id: str, store_id: str | None = None) -> Product | None:
        """Look up a single product by productId in store catalog (and /products/{id} fallback)."""
        cat = await self.get_store_catalog(store_id)
        for p in cat.products:
            if p.productId == product_id:
                return p
        raw = await self._request("GET", f"/products/{product_id}", use_guest=not bool(self.session.token))
        if isinstance(raw, dict) and raw.get("productId"):
            return Product.model_validate(raw)
        return None

    async def get_product_by_barcode(
        self,
        barcode: str,
        store_id: str | None = None,
    ) -> Product | None:
        """Resolve product by EAN barcode via local catalog index or authenticated API."""
        code = barcode.strip()
        sid = store_id or self.session.store_id
        cache_key = f"store:{sid}" if (sid and self.session.token) else "guest"
        if cache_key not in self._barcode_index:
            await self.get_store_catalog(sid)
        hit = self._barcode_index.get(cache_key, {}).get(code)
        if hit is not None:
            return hit
        if sid and self.session.token:
            raw = await self._request(
                "GET",
                "/products/barcode",
                require_auth=True,
                params={"storeId": sid, "barCode": code},
            )
            if isinstance(raw, dict) and raw.get("productId"):
                return Product.model_validate(raw)
        return None

    # ---- Stores (Auth required) ----

    async def get_stores(self) -> list[Store]:
        """List all Blyzenko stores (requires authentication)."""
        raw = await self._request("GET", "/stores", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("stores", []) if isinstance(raw, dict) else []
        return [Store.model_validate(r) for r in rows if isinstance(r, dict)]

    async def get_stores_in_radius(self, lat: float, lng: float) -> list[Store]:
        """Find nearby Blyzenko stores around coordinates (requires authentication)."""
        raw = await self._request(
            "GET",
            "/stores/radius",
            require_auth=True,
            params={"lat": lat, "lng": lng},
        )
        rows = raw if isinstance(raw, list) else raw.get("stores", []) if isinstance(raw, dict) else []
        return [Store.model_validate(r) for r in rows if isinstance(r, dict)]

    async def get_self_pickup_stores(self) -> list[Store]:
        """List stores available for self-pickup (requires authentication)."""
        raw = await self._request("GET", "/stores/self/available", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("stores", []) if isinstance(raw, dict) else []
        return [Store.model_validate(r) for r in rows if isinstance(r, dict)]

    # ---- Cart Calculation & Orders (Auth required) ----

    async def calculate_order(
        self,
        items: list[CartCalcItem | dict[str, Any]],
        *,
        store_id: str | None = None,
        delivery_action: str = "self",
        bonuses_to_write_off: float | int = 0,
    ) -> Any:
        """Preview/calculate order totals, discounts, and bonuses via POST /orders/calculate."""
        sid = self._resolve_store_id(store_id)
        payload = self._build_calculate_payload(items, sid, delivery_action, bonuses_to_write_off)
        return await self._request("POST", "/orders/calculate", require_auth=True, json_body=payload)

    async def cancel_calculate(self) -> Any:
        """Cancel active order bonus/calculation reservation."""
        return await self._request("POST", "/orders/calculate/cancel", require_auth=True, json_body={})

    async def get_profile(self, user_id: str | None = None) -> Any:
        """Fetch authenticated customer profile, saved addresses, and bonus balance."""
        uid = user_id or self.session.user.get("_id")
        if not uid:
            raise AuthRequiredError("Missing user _id in session; re-authenticate via OTP.")
        return await self._request("GET", f"/users/{uid}/creatio", require_auth=True)

    async def get_orders(self, user_id: str | None = None) -> list[OrderSummary]:
        """Fetch authenticated user's order history (/users/{userId}/orders)."""
        uid = user_id or self.session.user.get("_id")
        if not uid:
            raise AuthRequiredError("Missing user _id in session; re-authenticate via OTP.")
        raw = await self._request("GET", f"/users/{uid}/orders", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("orders", []) if isinstance(raw, dict) else []
        return [OrderSummary.model_validate(r) for r in rows if isinstance(r, dict)]

    async def get_active_orders(self, user_id: str | None = None) -> list[OrderSummary]:
        """Fetch authenticated user's currently active orders."""
        uid = user_id or self.session.user.get("_id")
        if not uid:
            raise AuthRequiredError("Missing user _id in session; re-authenticate via OTP.")
        raw = await self._request("GET", f"/users/{uid}/orders/active", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("orders", []) if isinstance(raw, dict) else []
        return [OrderSummary.model_validate(r) for r in rows if isinstance(r, dict)]

    async def get_order(self, order_id: str) -> Any:
        """Fetch details for one order."""
        return await self._request("GET", f"/orders/{order_id}", require_auth=True)

    async def get_order_receipt(self, order_id: str) -> Any:
        """Fetch digital receipt for an order."""
        return await self._request("GET", f"/orders/{order_id}/receipt", require_auth=True)

    async def get_global_settings(self) -> Any:
        """Fetch live global operating settings, delivery discounts, status timings, and pickup wait limits."""
        return await self._request("GET", "/settings/global", require_auth=True)

    async def get_cancel_reasons(self) -> list[dict[str, Any]]:
        """Fetch valid client cancellation reasons via GET /orders/cancel-reasons."""
        raw = await self._request("GET", "/orders/cancel-reasons", require_auth=True)
        return list(raw) if isinstance(raw, list) else []

    async def create_order(
        self,
        order_payload: dict[str, Any],
        *,
        confirm_purchase: bool = False,
    ) -> Any:
        """Submit a real order ONLY when confirm_purchase=True is explicitly passed."""
        if not confirm_purchase:
            raise ValueError(
                "Refusing to submit a live order without confirm_purchase=True. "
                "Use calculate_order() for a safe price preview."
            )
        return await self._request("POST", "/orders", require_auth=True, json_body=order_payload)

    async def cancel_order(
        self,
        order_id: str,
        *,
        cancel_reason: str | None = None,
        comment: str = "",
        confirm_cancel: bool = False,
    ) -> Any:
        """Cancel an active Blyzenko order ONLY when confirm_cancel=True is passed explicitly."""
        if not confirm_cancel:
            raise ValueError("Refusing to cancel a Blyzenko order without confirm_cancel=True.")
        reason_id = (cancel_reason or "").strip() or DEFAULT_CANCEL_REASON_ID
        return await self._request(
            "POST",
            f"/orders/{order_id}/cancel",
            require_auth=True,
            json_body={"cancelReason": reason_id, "comment": comment.strip()},
        )


class BlyzenkoClient(_BlyzenkoBase):
    """Synchronous pure-HTTP client for Blyzenko."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._client: httpx.Client | None = None

    def __enter__(self) -> BlyzenkoClient:
        self._ensure_client()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _ensure_client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                follow_redirects=True,
            )
        return self._client

    def close(self) -> None:
        """Close the underlying httpx Client."""
        if self._client is not None and not self._client.is_closed:
            self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        require_auth: bool = False,
        use_guest: bool = False,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
    ) -> Any:
        client = self._ensure_client()
        headers = self._auth_headers(require_auth=require_auth, use_guest=use_guest)
        resp = client.request(
            method,
            path,
            headers=headers,
            params=params,
            json=json_body,
        )
        return self._parse_response(resp)

    def check_phone(self, phone: str) -> dict[str, Any]:
        """Check whether a phone number is registered with Blyzenko."""
        norm = normalize_phone(phone)
        data = self._request("POST", "/auth/check-phone", json_body={"phone": norm})
        return data if isinstance(data, dict) else {"result": data}

    def request_otp(self, phone: str) -> OtpRequestResult:
        """Send an SMS OTP code to the user's phone via POST /auth/confirm."""
        norm = normalize_phone(phone)
        exists_resp = self.check_phone(norm)
        res = self._request(
            "POST",
            "/auth/confirm",
            json_body={"phone": norm, "deviceId": self.session.device_id},
        )
        return self._save_otp_challenge(norm, res, exists=exists_resp.get("exists"))

    def verify_otp(
        self,
        code: str | int,
        *,
        phone: str | None = None,
        password: str | None = None,
    ) -> BlyzenkoSession:
        """Verify SMS OTP via POST /auth/login-transition and save session token."""
        target_phone = normalize_phone(phone or self.session.phone or "")
        code_str = str(code).strip()
        confirm_val: int | str = int(code_str) if code_str.isdigit() else code_str
        payload: dict[str, Any] = {
            "phone": target_phone,
            "confirm": confirm_val,
            "deviceId": self.session.device_id,
        }
        if password is not None:
            payload["password"] = password
        res = self._request("POST", "/auth/login-transition", json_body=payload)
        return self._apply_login_result(target_phone, res)

    def auth_status(self) -> Any:
        """Return current user/auth status for stored token."""
        return self._request("GET", "/auth/status", require_auth=True)

    def get_guest_catalog(self, *, force_refresh: bool = False) -> StoreCatalog:
        """Fetch default public store + global catalog without login."""
        cached = self._get_cached_catalog("guest", force_refresh)
        if cached is not None:
            return cached
        raw = self._request("GET", "/stores/guest-catalog-v2", use_guest=True)
        return self._parse_catalog_payload(raw, "guest")

    def get_store_catalog(
        self,
        store_id: str | None = None,
        *,
        force_refresh: bool = False,
    ) -> StoreCatalog:
        """Fetch store-specific catalog if store_id & auth exist, else guest catalog."""
        sid = store_id or self.session.store_id
        if not sid or not self.session.token:
            return self.get_guest_catalog(force_refresh=force_refresh)
        cache_key = f"store:{sid}"
        cached = self._get_cached_catalog(cache_key, force_refresh)
        if cached is not None:
            return cached
        if not self._global_catalog_by_id:
            self.get_guest_catalog()
        raw = self._request("GET", f"/stores/{sid}/catalog", require_auth=True)
        return self._parse_catalog_payload(raw, cache_key)

    def list_categories(self, store_id: str | None = None) -> list[GroupNode]:
        """Return store category hierarchy."""
        return self.get_store_catalog(store_id).groups

    def search_products(
        self,
        query: str = "",
        *,
        store_id: str | None = None,
        category_id: str | None = None,
        promo_only: bool = False,
        novelty_only: bool = False,
        in_stock_only: bool = True,
        limit: int = 25,
        offset: int = 0,
    ) -> list[Product]:
        """Search and filter store products."""
        return self._filter_and_score_products(
            self.get_store_catalog(store_id).products,
            query=query,
            category_id=category_id,
            promo_only=promo_only,
            novelty_only=novelty_only,
            in_stock_only=in_stock_only,
            limit=limit,
            offset=offset,
        )

    def get_promo_products(
        self,
        store_id: str | None = None,
        *,
        limit: int = 40,
        offset: int = 0,
    ) -> list[Product]:
        """Return discounted products sorted by highest percent off."""
        return self.search_products(
            "",
            store_id=store_id,
            promo_only=True,
            in_stock_only=True,
            limit=limit,
            offset=offset,
        )

    def get_product(self, product_id: str, store_id: str | None = None) -> Product | None:
        """Look up a single product by productId."""
        for p in self.get_store_catalog(store_id).products:
            if p.productId == product_id:
                return p
        raw = self._request("GET", f"/products/{product_id}", use_guest=not bool(self.session.token))
        if isinstance(raw, dict) and raw.get("productId"):
            return Product.model_validate(raw)
        return None

    def get_product_by_barcode(self, barcode: str, store_id: str | None = None) -> Product | None:
        """Resolve product by EAN barcode."""
        code = barcode.strip()
        sid = store_id or self.session.store_id
        cache_key = f"store:{sid}" if (sid and self.session.token) else "guest"
        if cache_key not in self._barcode_index:
            self.get_store_catalog(sid)
        hit = self._barcode_index.get(cache_key, {}).get(code)
        if hit is not None:
            return hit
        if sid and self.session.token:
            raw = self._request(
                "GET",
                "/products/barcode",
                require_auth=True,
                params={"storeId": sid, "barCode": code},
            )
            if isinstance(raw, dict) and raw.get("productId"):
                return Product.model_validate(raw)
        return None

    def get_stores(self) -> list[Store]:
        """List all Blyzenko stores (requires authentication)."""
        raw = self._request("GET", "/stores", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("stores", []) if isinstance(raw, dict) else []
        return [Store.model_validate(r) for r in rows if isinstance(r, dict)]

    def get_stores_in_radius(self, lat: float, lng: float) -> list[Store]:
        """Find nearby Blyzenko stores around coordinates."""
        raw = self._request("GET", "/stores/radius", require_auth=True, params={"lat": lat, "lng": lng})
        rows = raw if isinstance(raw, list) else raw.get("stores", []) if isinstance(raw, dict) else []
        return [Store.model_validate(r) for r in rows if isinstance(r, dict)]

    def get_self_pickup_stores(self) -> list[Store]:
        """List stores available for self-pickup."""
        raw = self._request("GET", "/stores/self/available", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("stores", []) if isinstance(raw, dict) else []
        return [Store.model_validate(r) for r in rows if isinstance(r, dict)]

    def calculate_order(
        self,
        items: list[CartCalcItem | dict[str, Any]],
        *,
        store_id: str | None = None,
        delivery_action: str = "self",
        bonuses_to_write_off: float | int = 0,
    ) -> Any:
        """Preview/calculate order totals via POST /orders/calculate."""
        sid = self._resolve_store_id(store_id)
        payload = self._build_calculate_payload(items, sid, delivery_action, bonuses_to_write_off)
        return self._request("POST", "/orders/calculate", require_auth=True, json_body=payload)

    def get_profile(self, user_id: str | None = None) -> Any:
        """Fetch authenticated customer profile, saved addresses, and bonus balance."""
        uid = user_id or self.session.user.get("_id")
        if not uid:
            raise AuthRequiredError("Missing user _id in session; re-authenticate via OTP.")
        return self._request("GET", f"/users/{uid}/creatio", require_auth=True)

    def get_orders(self, user_id: str | None = None) -> list[OrderSummary]:
        """Fetch authenticated user's order history (/users/{userId}/orders)."""
        uid = user_id or self.session.user.get("_id")
        if not uid:
            raise AuthRequiredError("Missing user _id in session; re-authenticate via OTP.")
        raw = self._request("GET", f"/users/{uid}/orders", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("orders", []) if isinstance(raw, dict) else []
        return [OrderSummary.model_validate(r) for r in rows if isinstance(r, dict)]

    def get_active_orders(self, user_id: str | None = None) -> list[OrderSummary]:
        """Fetch authenticated user's currently active orders."""
        uid = user_id or self.session.user.get("_id")
        if not uid:
            raise AuthRequiredError("Missing user _id in session; re-authenticate via OTP.")
        raw = self._request("GET", f"/users/{uid}/orders/active", require_auth=True)
        rows = raw if isinstance(raw, list) else raw.get("orders", []) if isinstance(raw, dict) else []
        return [OrderSummary.model_validate(r) for r in rows if isinstance(r, dict)]

    def get_order_receipt(self, order_id: str) -> Any:
        """Fetch digital receipt for an order."""
        return self._request("GET", f"/orders/{order_id}/receipt", require_auth=True)

    def cancel_calculate(self) -> Any:
        """Cancel active order bonus/calculation reservation."""
        return self._request("POST", "/orders/calculate/cancel", require_auth=True, json_body={})

    def get_order(self, order_id: str) -> Any:
        """Fetch details for one order."""
        return self._request("GET", f"/orders/{order_id}", require_auth=True)

    def get_global_settings(self) -> Any:
        """Fetch live global operating settings, delivery discounts, status timings, and pickup wait limits."""
        return self._request("GET", "/settings/global", require_auth=True)

    def get_cancel_reasons(self) -> list[dict[str, Any]]:
        """Fetch valid client cancellation reasons via GET /orders/cancel-reasons."""
        raw = self._request("GET", "/orders/cancel-reasons", require_auth=True)
        return list(raw) if isinstance(raw, list) else []

    def create_order(
        self,
        order_payload: dict[str, Any],
        *,
        confirm_purchase: bool = False,
    ) -> Any:
        """Submit a real order ONLY when confirm_purchase=True is explicitly passed."""
        if not confirm_purchase:
            raise ValueError(
                "Refusing to submit a live order without confirm_purchase=True. "
                "Use calculate_order() for a safe price preview."
            )
        return self._request("POST", "/orders", require_auth=True, json_body=order_payload)

    def cancel_order(
        self,
        order_id: str,
        *,
        cancel_reason: str | None = None,
        comment: str = "",
        confirm_cancel: bool = False,
    ) -> Any:
        """Cancel an active Blyzenko order ONLY when confirm_cancel=True is passed explicitly."""
        if not confirm_cancel:
            raise ValueError("Refusing to cancel a Blyzenko order without confirm_cancel=True.")
        reason_id = (cancel_reason or "").strip() or DEFAULT_CANCEL_REASON_ID
        return self._request(
            "POST",
            f"/orders/{order_id}/cancel",
            require_auth=True,
            json_body={"cancelReason": reason_id, "comment": comment.strip()},
        )
