from __future__ import annotations

from typing import Any, Dict, List, Optional

from .generators import DataGenerator
from .graph import EntityGraph
from .masking import PIIMasker
from ..contracts.openapi import load_spec, find_operation, get_request_schema


class TestDataFactory:
    """Cross-component test data factory.

    - deterministic when seeded
    - schema-aware (JSON Schema / OpenAPI request schema)
    - keeps entity references consistent via EntityGraph
    - can mask/anonymize real data
    """

    __test__ = False  # prevent pytest collection warning

    def __init__(self, seed: Optional[int] = 42, graph: Optional[EntityGraph] = None):
        self.gen = DataGenerator(seed=seed)
        self.graph = graph or EntityGraph()
        self.masker = PIIMasker(mode="anonymize")

    # ---------- primitives ----------

    def new_id(self, prefix: str = "ID") -> str:
        return f"{prefix}-{self.gen.int(10000, 99999)}"

    def uuid(self) -> str:
        return self.gen.uuid()

    # ---------- schema-aware ----------

    def from_schema(self, schema: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        data = self.gen.from_json_schema(schema)
        if not isinstance(data, dict):
            data = {"value": data}
        if overrides:
            data = _deep_merge(data, overrides)
        return data

    def from_openapi_request(
        self,
        spec: Dict[str, Any],
        *,
        operation_id: Optional[str] = None,
        method: Optional[str] = None,
        path: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        op_info = find_operation(spec, operation_id=operation_id, method=method, path=path)
        schema = get_request_schema(spec, op_info["operation"])
        if not schema:
            data: Dict[str, Any] = {}
        else:
            data = self.from_schema(schema, overrides=None)
        if overrides:
            data = _deep_merge(data, overrides)
        return data

    # ---------- domain builders (generic but practical) ----------

    def build_customer(self, overrides: Optional[Dict[str, Any]] = None, store: bool = True) -> Dict[str, Any]:
        cid = self.new_id("CUST")
        data = {
            "id": cid,
            "customerId": cid,
            "name": self.gen.name(),
            "email": self.gen.email(),
            "phone": self.gen.phone(),
            "status": "ACTIVE",
            "createdAt": self.gen.iso_datetime(),
        }
        if overrides:
            data = _deep_merge(data, overrides)
        entity_id = data.get("id") or data.get("customerId") or cid
        if store:
            self.graph.store("customer", str(entity_id), data, source="factory")
        return data

    def build_order(
        self,
        *,
        customer_id: Optional[str] = None,
        overrides: Optional[Dict[str, Any]] = None,
        store: bool = True,
    ) -> Dict[str, Any]:
        oid = self.new_id("ORD")
        if not customer_id:
            # try graph
            try:
                customer_id = str(self.graph.ref("customer", "id"))
            except KeyError:
                customer_id = self.new_id("CUST")
        qty = self.gen.int(1, 5)
        unit_price = self.gen.money_amount(10, 200)
        data = {
            "id": oid,
            "orderId": oid,
            "customerId": customer_id,
            "items": [
                {
                    "sku": f"SKU-{self.gen.string('', 5).upper()}",
                    "qty": qty,
                    "unitPrice": unit_price,
                }
            ],
            "amount": round(qty * unit_price, 2),
            "currency": "USD",
            "status": "PENDING",
            "createdAt": self.gen.iso_datetime(),
        }
        if overrides:
            data = _deep_merge(data, overrides)
        entity_id = data.get("id") or data.get("orderId") or oid
        if store:
            self.graph.store("order", str(entity_id), data, source="factory")
        return data

    def build_invoice(
        self,
        *,
        order_id: Optional[str] = None,
        customer_id: Optional[str] = None,
        amount: Optional[float] = None,
        overrides: Optional[Dict[str, Any]] = None,
        store: bool = True,
    ) -> Dict[str, Any]:
        inv_id = self.new_id("INV")
        if not order_id:
            try:
                order_id = str(self.graph.ref("order", "id"))
            except KeyError:
                order_id = self.new_id("ORD")
        if not customer_id:
            try:
                customer_id = str(self.graph.ref("order", "customerId"))
            except KeyError:
                try:
                    customer_id = str(self.graph.ref("customer", "id"))
                except KeyError:
                    customer_id = self.new_id("CUST")
        if amount is None:
            try:
                amount = float(self.graph.ref("order", "amount"))
            except Exception:
                amount = self.gen.money_amount(10, 500)
        data = {
            "id": inv_id,
            "invoiceId": inv_id,
            "orderId": order_id,
            "customerId": customer_id,
            "amount": amount,
            "currency": "USD",
            "status": "CREATED",
            "createdAt": self.gen.iso_datetime(),
        }
        if overrides:
            data = _deep_merge(data, overrides)
        entity_id = data.get("id") or data.get("invoiceId") or inv_id
        if store:
            self.graph.store("invoice", str(entity_id), data, source="factory")
        return data

    def build_payment(
        self,
        *,
        order_id: Optional[str] = None,
        invoice_id: Optional[str] = None,
        amount: Optional[float] = None,
        overrides: Optional[Dict[str, Any]] = None,
        store: bool = True,
    ) -> Dict[str, Any]:
        pay_id = self.new_id("PAY")
        if not order_id:
            try:
                order_id = str(self.graph.ref("order", "id"))
            except KeyError:
                order_id = self.new_id("ORD")
        if not invoice_id:
            try:
                invoice_id = str(self.graph.ref("invoice", "id"))
            except KeyError:
                invoice_id = None
        if amount is None:
            try:
                amount = float(self.graph.ref("invoice", "amount"))
            except Exception:
                amount = self.gen.money_amount(10, 500)
        data = {
            "id": pay_id,
            "paymentId": pay_id,
            "orderId": order_id,
            "invoiceId": invoice_id,
            "amount": amount,
            "currency": "USD",
            "method": self.gen.choice(["CARD", "UPI", "BANK_TRANSFER"]),
            "status": "AUTHORIZED",
            "createdAt": self.gen.iso_datetime(),
        }
        if overrides:
            data = _deep_merge(data, overrides)
        entity_id = data.get("id") or data.get("paymentId") or pay_id
        if store:
            self.graph.store("payment", str(entity_id), data, source="factory")
        return data

    # ---------- masking ----------

    def mask(self, data: Any, mode: str = "anonymize") -> Any:
        masker = PIIMasker(mode=mode)
        return masker.mask_record(data)

    # ---------- graph helpers ----------

    def ref(self, entity_type: str, field: str = "id", entity_id: Optional[str] = None) -> Any:
        return self.graph.ref(entity_type, field=field, entity_id=entity_id)

    def snapshot(self) -> Dict[str, Any]:
        return self.graph.summary()


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out
