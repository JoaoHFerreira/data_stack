"""Warehouses, suppliers, supplier catalogue and purchase orders (MySQL ``operations``)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from faker import Faker

from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.messy import Messifier
from oltp_simulator.rng import Rand, make_faker

Row = dict[str, Any]
FOUR = Decimal("0.0001")
CERTIFICATIONS = ("ISO9001", "ISO14001", "FSC", "FairTrade", "INMETRO", "UL", "CE")


def warehouse_count(scale: float) -> int:
    """4..12 warehouses: always both countries, more for bigger scales."""
    return max(4, min(len(ref.WAREHOUSES), 4 + 2 * math.ceil(math.sqrt(scale))))


def po_number(rng: Rand) -> str:
    return f"PO-{rng.code(10)}"


def unit_cost(rng: Rand, base_usd: float, currency: str) -> Decimal:
    fx = ref.FX_BRL_PER_USD if currency == "BRL" else 1.0
    return Decimal(str(base_usd * fx * rng.uniform(0.35, 0.6))).quantize(FOUR)


class OperationsFactory:
    def __init__(self, seed: int, label: str, messiness: float) -> None:
        self.rng = Rand(seed, label, "operations")
        self.mess = Messifier(Rand(seed, label, "operations-mess"), messiness)
        self.fakers: dict[str, Faker] = {
            "BR": make_faker("pt_BR", seed, label, "suppliers"),
            "US": make_faker("en_US", seed, label, "suppliers"),
        }

    def warehouses(self, n: int, created_at: datetime) -> list[Row]:
        rows = []
        for i, w in enumerate(ref.WAREHOUSES[:n], start=1):
            opened = created_at - timedelta(days=self.rng.randrange(30, 2000))
            rows.append(
                {
                    "warehouse_id": i,
                    "warehouse_code": w.code,
                    "name": w.name,
                    "city": w.city,
                    "state_code": w.state,
                    "country_code": w.country,
                    "timezone": w.timezone,
                    "capacity_units": w.capacity,
                    "is_active": True,
                    "opened_on": opened.date(),
                    "created_at": created_at,
                    "updated_at": created_at,
                }
            )
        return rows

    def supplier(self, supplier_id: int, created_at: datetime, reference_time: datetime) -> Row:
        rng, mess = self.rng, self.mess
        country = "BR" if rng.chance(0.6) else "US"
        fake = self.fakers[country]
        name = fake.company()
        deleted = rng.chance(0.05)
        deleted_at = rng.between(created_at, reference_time) if deleted else None
        contact = fake.name()
        domain = name.split()[0].lower().strip(",.")
        email = f"{contact.split()[0].lower()}@{domain}.example"
        return {
            "supplier_id": supplier_id,
            "supplier_code": f"SUP-{supplier_id:05d}",
            "name": mess.text(name, 1.5),
            "tax_id": rng.sometimes(0.9, lambda: self._supplier_tax_id(fake, country)),
            "contact_name": contact if rng.chance(0.85) else None,
            "contact_email": rng.sometimes(0.9, lambda: email.upper() if mess.hit() else email),
            "phone": fake.phone_number() if rng.chance(0.8) else None,
            "country_code": country,
            "city": rng.pick(ref.CITIES[country])[0] if rng.chance(0.9) else None,
            "rating": Decimal(str(round(rng.uniform(2.5, 5.0), 2))) if rng.chance(0.8) else None,
            "payment_terms_days": rng.pick((30, 45, 60, 90)),
            "is_active": not deleted,
            "is_deleted": deleted,
            "deleted_at": deleted_at,
            "metadata": {
                "incoterm": rng.pick(("FOB", "CIF", "EXW", "DDP")),
                "certifications": sorted({rng.pick(CERTIFICATIONS) for _ in range(rng.randrange(0, 3))}),
                "portal_access": rng.chance(0.5),
            },
            "created_at": created_at,
            "updated_at": deleted_at or created_at,
        }

    def _supplier_tax_id(self, fake: Any, country: str) -> str:
        rng = self.rng
        return fake.cnpj() if country == "BR" else f"{rng.digits(2)}-{rng.digits(7)}"

    def supplier_product(  # noqa: PLR0913, PLR0917 -- every argument is a column of the row
        self,
        supplier_product_id: int,
        supplier: Row,
        sku: str,
        base_usd: float,
        preferred: bool,
        created_at: datetime,
    ) -> Row:
        rng = self.rng
        currency = "BRL" if supplier["country_code"] == "BR" else "USD"
        return {
            "supplier_product_id": supplier_product_id,
            "supplier_id": supplier["supplier_id"],
            "sku": sku,
            "supplier_sku": f"{supplier['supplier_code'][-3:]}-{rng.code(6)}",
            "unit_cost": unit_cost(rng, base_usd, currency),
            "currency": currency,
            "lead_time_days": rng.randrange(3, 45),
            "min_order_qty": rng.pick((1, 5, 10, 12, 24, 50)),
            "is_preferred": preferred,
            "created_at": created_at,
            "updated_at": created_at,
        }
