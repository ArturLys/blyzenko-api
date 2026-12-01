"""Pydantic v2 models for Blyzenko API entities."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _LooseModel(BaseModel):
    """Base model preserving unknown fields returned by upstream APIs."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)


class Discount(_LooseModel):
    """Promotional discount attached to a store-catalog product."""

    amount: float | None = None
    amountPerKg: float | None = None
    percent: float | None = None
    start: str | None = None
    end: str | None = None


class BarcodeEntry(_LooseModel):
    """Additional pack barcode attached to a catalog product."""

    barCode: str = ""
    packQuantity: float | int = 1


class Product(_LooseModel):
    """Merged catalog + store inventory item."""

    productId: str
    cashDeskId: int | None = None
    name: str = ""
    brandName: str | None = None
    description: str | None = None
    country: str | None = None
    barCode: str | None = None
    barCodes: list[BarcodeEntry] = Field(default_factory=list)
    weightBarCode: str | None = None
    weight: float | None = None
    weightNetto: float | None = None
    measurementUnit: str | None = None
    multiplicityDelivery: float | int | None = None
    minPurchaseAmount: float | int | None = None
    img: str | None = None
    imgPreview: str | None = None
    groupId: str | None = None
    categoryId: str | None = None
    familyId: str | None = None
    storeId: str | None = None
    price: float | None = None
    regularPrice: float | None = None
    availableQuantity: float | int | None = None
    discount: Discount | None = None
    bonuses: list[dict[str, Any]] = Field(default_factory=list)
    isAvailable: bool = False
    isPromoted: bool = False
    isNovelty: bool = False
    isTop4: bool = False
    canSellToUnderage: bool | None = None
    alcoholPercent: float | None = None

    @property
    def is_weighted(self) -> bool:
        """Return True if product is sold by weight (measurementUnit == 'кг')."""
        return (self.measurementUnit or "").strip().lower() in ("кг", "kg")

    @property
    def store_mongo_id(self) -> str:
        """Return store catalog Mongo _id needed when submitting POST /orders."""
        extra_id = (self.model_extra or {}).get("_id")
        return str(extra_id) if extra_id else self.productId

    @property
    def effective_weight(self) -> float:
        """Return unit weight in kg for order payload calculations."""
        val = self.weight if self.weight is not None else self.weightNetto
        try:
            return max(0.0, float(val)) if val is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    @property
    def step_kg(self) -> float:
        """Return minimum/order step weight in kg for weighted items."""
        val = self.multiplicityDelivery or self.weightNetto or self.weight or 1
        try:
            f = float(val)
            return f if f > 0 else 1.0
        except (TypeError, ValueError):
            return 1.0

    @property
    def effective_price(self) -> float | None:
        """Return current selling price per step (or unit for piece items)."""
        if self.price is not None:
            return round(float(self.price), 2)
        if self.discount:
            if self.is_weighted and self.discount.amountPerKg is not None:
                return round(float(self.discount.amountPerKg) * self.step_kg, 2)
            if self.discount.amount is not None:
                return round(float(self.discount.amount), 2)
        return self.regular_step_price

    @property
    def regular_step_price(self) -> float | None:
        """Return regular (pre-discount) price per step, scaling weighted 100g prices properly."""
        if self.regularPrice is None:
            return None
        reg = float(self.regularPrice)
        if self.is_weighted:
            return round(reg * 10.0 * self.step_kg, 2)
        return round(reg, 2)

    @property
    def price_per_kg(self) -> float | None:
        """Return price per 1 kg for weighted (measurementUnit == 'кг') items."""
        if not self.is_weighted:
            return None
        if self.discount and self.discount.amountPerKg is not None:
            return round(float(self.discount.amountPerKg), 2)
        if self.price is not None:
            return round(float(self.price) / self.step_kg, 2)
        if self.regularPrice is not None:
            return round(float(self.regularPrice) * 10.0, 2)
        return None

    @property
    def discount_percent(self) -> float:
        """Compute discount percentage from discount object or step price delta."""
        if self.discount and self.discount.percent is not None:
            return float(self.discount.percent)
        reg = self.regular_step_price
        eff = self.effective_price
        if reg and eff and reg > eff:
            return round((1.0 - eff / reg) * 100.0, 1)
        return 0.0


class FamilyNode(_LooseModel):
    """Leaf product family inside a category."""

    familyId: str
    name: str
    productIds: list[str] = Field(default_factory=list)


class CategoryNode(_LooseModel):
    """Category node inside a top-level group."""

    categoryId: str
    name: str
    img: str | None = None
    families: list[FamilyNode] = Field(default_factory=list)

    @property
    def product_count(self) -> int:
        """Return total number of product IDs across child families."""
        return sum(len(f.productIds) for f in self.families)


class GroupNode(_LooseModel):
    """Top-level store aisle/group."""

    groupId: str
    name: str
    img: str | None = None
    order: int | None = None
    categories: list[CategoryNode] = Field(default_factory=list)

    @property
    def product_count(self) -> int:
        """Return total number of product IDs in this group."""
        return sum(cat.product_count for cat in self.categories)


class Store(_LooseModel):
    """Blyzenko retail store metadata."""

    storeId: str | None = None
    shopNumber: int | None = None
    address: str = ""
    phone: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    isSelfPickupAvailable: bool | None = None
    workTime: dict[str, Any] = Field(default_factory=dict)
    fullAddress: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)
    distance: float | None = None

    @property
    def resolved_id(self) -> str:
        """Return Mongo ObjectId (_id) required by /stores/{id}/catalog and /orders/calculate."""
        extra_id = (self.model_extra or {}).get("_id")
        if extra_id:
            return str(extra_id)
        if self.storeId:
            return str(self.storeId)
        return str(self.shopNumber or "")


class StoreCatalog(_LooseModel):
    """Parsed catalog snapshot for a Blyzenko store."""

    store: Store
    catalogSyncId: str | None = None
    groups: list[GroupNode] = Field(default_factory=list)
    products: list[Product] = Field(default_factory=list)


class CartCalcItem(_LooseModel):
    """Item payload required by POST /orders/calculate."""

    productId: str
    quantity: float | int = 1
    cashDeskId: int | None = None
    price: float | None = None
    cashdeskDiscount: float = 0


class OtpRequestResult(_LooseModel):
    """Response from initiating OTP login via POST /auth/confirm."""

    phone: str
    exists: bool | None = None
    isStore: bool = False
    deviceId: str
    raw: dict[str, Any] = Field(default_factory=dict)


class OrderSummary(_LooseModel):
    """Order record returned by GET /orders or GET /orders/{id}."""

    status: str | None = None
    totalPrice: float | None = None
    products: list[dict[str, Any]] = Field(default_factory=list)
    createdAt: str | None = None

    @property
    def order_id(self) -> str:
        """Return Mongo/API order id."""
        model_extra = self.model_extra or {}
        return str(model_extra.get("_id") or model_extra.get("id") or "")


def merge_store_product(
    catalog_item: dict[str, Any] | None,
    store_item: dict[str, Any],
) -> Product:
    """Merge global catalog product fields with store-specific price and stock."""
    merged: dict[str, Any] = {}
    if catalog_item:
        merged.update(catalog_item)
    merged.update(store_item)
    # Keep catalog string categoryId/groupId if store_item overwrote with Mongo _id,
    # while preserving store_item inventory and pricing fields.
    if catalog_item:
        if "categoryId" in catalog_item:
            merged["catalogCategoryId"] = catalog_item["categoryId"]
        if "groupId" in catalog_item:
            merged["catalogGroupId"] = catalog_item["groupId"]
        if "familyId" in catalog_item:
            merged["catalogFamilyId"] = catalog_item["familyId"]
    merged["isPromoted"] = bool(merged.get("discount"))
    return Product.model_validate(merged)
