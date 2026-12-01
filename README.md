# blyzenko-api

Unofficial Python client, CLI, and bare-bones HTML browser for **Blyzenko** (`delivery2.blyzenko.com.ua`) grocery stores in Ukraine. Built directly on pure HTTP (`httpx` + Pydantic v2) instead of running Android emulators or headless Chromium (~25–40 MB RAM).

> **Educational & Community Project**
> This repository is an unofficial, community-maintained wrapper reverse-engineered for personal automation and research. Mobile endpoints, token formats, and store policies can change whenever Blyzenko updates its Android/iOS client. All methods raise typed errors (`AuthRequiredError`, `ApiResponseError`) with readable upstream messages instead of hiding breakage.

## What It Covers

- **Public catalog & promotions** via guest token (`GET /stores/guest-catalog-v2`), merged cleanly with store pricing and stock (`~3,800` SKUs).
- **SMS OTP authentication** (`POST /auth/confirm` + integer OTP check at `/auth/login-transition`) with local session persistence at `~/.config/blyzenko/session.json`.
- **Store discovery & pickup/delivery stores** (`/stores`, `/stores/radius`, `/stores/self/available`, `/stores/{_id}/catalog`).
- **Basket calculation, order details & global timings** (`POST /orders/calculate`, `POST /orders/calculate/cancel`, `GET /settings/global`, `/users/{id}/orders`, `GET /orders/{id}`, `GET /orders/cancel-reasons`).
- **Low-memory HTML & Markdown rendering**, including a tiny local HTTP browser (`blyzenko serve`).
- **Live checkout & cancel safety**: `build_order_payload(...)` mirrors the mobile app's exact `POST /orders` payload (supporting self-pickup with cash-on-counter `payment="cash"`), while `create_order(..., confirm_purchase=True)` and `cancel_order(..., confirm_cancel=True)` require explicit confirmation flags and are never exposed in CLI commands.

## Installation

```bash
pip install git+https://github.com/ArturLys/blyzenko-api.git
# or locally:
pip install -e .
```

## Python Usage

```python
from blyzenko_api import BlyzenkoClient

with BlyzenkoClient() as client:
    for item in client.search_products("молоко", limit=5):
        print(item.name, item.effective_price, item.availableQuantity, item.productId)
```

## CLI Quick Reference

```bash
# Public catalog search & discounts (no account needed)
blyzenko search "молоко"
blyzenko promos --limit 10
blyzenko barcode 4820181420437
blyzenko search "сир" --format html

# Sign in via SMS OTP (stores token in ~/.config/blyzenko/session.json)
blyzenko login --phone +380XXXXXXXXX
# Or non-interactive 2-step flow:
blyzenko request-otp --phone +380XXXXXXXXX
blyzenko verify-otp --code 1234

# Find nearby stores and pin your store's Mongo _id
blyzenko stores --lat 49.84 --lng 24.00
blyzenko set-store <MONGO_STORE_ID>

# Start ~25 MB bare-bones semantic HTML frontend
blyzenko serve --port 8761
```

## Configuration

- `BLYZENKO_TOKEN`: Auth token override
- `BLYZENKO_STORE_ID`: Default store Mongo `_id` override
- `BLYZENKO_SESSION_FILE`: Custom path for session JSON

Looking for Claude / AI agent integration? See **[blyzenko-mcp](https://github.com/ArturLys/blyzenko-mcp)**.
