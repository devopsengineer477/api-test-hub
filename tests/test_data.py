import json
from pathlib import Path

from ath.data.factory import TestDataFactory
from ath.data.masking import PIIMasker
from ath.data.graph import EntityGraph
from ath.contracts.openapi import load_spec


def test_deterministic_generation():
    f1 = TestDataFactory(seed=123)
    f2 = TestDataFactory(seed=123)
    c1 = f1.build_customer()
    c2 = f2.build_customer()
    assert c1 == c2
    assert c1["id"] == c2["id"]


def test_cross_component_references():
    f = TestDataFactory(seed=1)
    customer = f.build_customer()
    order = f.build_order()
    invoice = f.build_invoice()
    payment = f.build_payment()

    assert order["customerId"] == customer["id"]
    assert invoice["orderId"] == order["id"]
    assert invoice["customerId"] == customer["id"]
    assert invoice["amount"] == order["amount"]
    assert payment["orderId"] == order["id"]
    assert payment["invoiceId"] == invoice["id"]
    assert payment["amount"] == invoice["amount"]

    snap = f.snapshot()
    assert snap["total"] == 4
    assert snap["by_type"]["order"] == 1


def test_schema_generation_has_required_fields():
    f = TestDataFactory(seed=7)
    schema = {
        "type": "object",
        "required": ["customerId", "items"],
        "properties": {
            "customerId": {"type": "string"},
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["sku", "qty"],
                    "properties": {
                        "sku": {"type": "string"},
                        "qty": {"type": "integer", "minimum": 1, "maximum": 10},
                    },
                },
            },
        },
    }
    data = f.from_schema(schema)
    assert "customerId" in data
    assert isinstance(data["items"], list)
    assert len(data["items"]) >= 1
    assert "sku" in data["items"][0]
    assert isinstance(data["items"][0]["qty"], int)
    assert 1 <= data["items"][0]["qty"] <= 10


def test_openapi_request_generation():
    spec = load_spec("contracts/orders/openapi.yaml")
    f = TestDataFactory(seed=5)
    payload = f.from_openapi_request(spec, operation_id="createOrder", overrides={"customerId": "CUST-1"})
    assert payload["customerId"] == "CUST-1"
    assert isinstance(payload["items"], list)
    assert "sku" in payload["items"][0]
    assert "qty" in payload["items"][0]


def test_pii_mask_and_anonymize():
    record = {
        "name": "Real Name",
        "email": "real@example.com",
        "phone": "+91-9999999999",
        "customerId": "CUST-1",
        "notes": "ok",
    }
    masked = PIIMasker(mode="mask").mask_record(record)
    assert masked["name"] == "***REDACTED***"
    assert masked["email"] == "***REDACTED***"
    assert masked["phone"] == "***REDACTED***"
    assert masked["customerId"] == "CUST-1"
    assert masked["notes"] == "ok"

    anon = PIIMasker(mode="anonymize").mask_record(record)
    assert anon["name"] != "Real Name"
    assert anon["email"] != "real@example.com"
    assert anon["email"].endswith("@example.test")
    assert anon["customerId"] == "CUST-1"


def test_entity_graph_ref():
    g = EntityGraph()
    g.store("customer", "C1", {"id": "C1", "name": "X"})
    g.store("order", "O1", {"id": "O1", "customerId": "C1"})
    assert g.ref("customer", "id") == "C1"
    assert g.ref("order", "customerId") == "C1"
    assert g.latest("order").entity_id == "O1"
