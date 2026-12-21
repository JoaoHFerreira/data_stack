"""Customers and addresses (``crm`` schema), shared by the seed and the workload."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from faker import Faker

from oltp_simulator.config import SUPPORTED_LOCALES
from oltp_simulator.generators import reference as ref
from oltp_simulator.generators.messy import Messifier, ascii_slug, email_variant, tax_id_variant
from oltp_simulator.rng import Rand, cumulative, make_faker

SEGMENTS = (("consumer", 85), ("smb", 7), ("enterprise", 2), ("vip", 6))
CUSTOMER_TAGS = ("newsletter", "app_user", "referral", "black_friday", "high_value", "b2b", "support_vip")
EMAIL_DOMAINS = {
    "BR": ("gmail.com", "hotmail.com", "outlook.com", "yahoo.com.br", "uol.com.br", "bol.com.br"),
    "US": ("gmail.com", "yahoo.com", "outlook.com", "icloud.com", "aol.com", "proton.me"),
}

Row = dict[str, Any]
EMAIL_STYLE_UNDERSCORE = 1
EMAIL_STYLE_INITIAL = 2


class PeopleFactory:
    """Builds ``crm.customers`` / ``crm.addresses`` rows deterministically."""

    def __init__(
        self, seed: int, label: str, locales: dict[str, float], messiness: float, today: date
    ) -> None:
        self.rng = Rand(seed, label, "people")
        self.mess = Messifier(Rand(seed, label, "people-mess"), messiness)
        self.today = today
        self.locales = [loc for loc, w in locales.items() if w > 0]
        self.locale_cum = cumulative([locales[loc] for loc in self.locales])
        self.fakers: dict[str, Faker] = {loc: make_faker(loc, seed, label, "people") for loc in self.locales}
        self._cities = {c: cumulative([w for _, _, w, _ in rows]) for c, rows in ref.CITIES.items()}

    def pick_locale(self) -> str:
        return self.rng.pick_cum(self.locales, self.locale_cum)

    def email_for(self, first: str, last: str, country: str) -> str:
        rng = self.rng
        local = ascii_slug(f"{first} {last}") or "customer"
        style = rng.randrange(4)
        if style == EMAIL_STYLE_UNDERSCORE:
            local = local.replace(".", "_")
        elif style == EMAIL_STYLE_INITIAL and "." in local:
            local = f"{local[0]}{local.split('.')[-1]}"
        if rng.chance(0.65):
            local = f"{local}{rng.randrange(1, 9999)}"
        return f"{local}@{rng.pick(EMAIL_DOMAINS[country])}"

    def unique_email(self, first: str, last: str, country: str, emails_in_use: set[str] | None) -> str:
        email = self.email_for(first, last, country)
        if emails_in_use is None:
            return email
        while email in emails_in_use:
            email = self.email_for(first, last, country)
        emails_in_use.add(email)
        return email

    def tax_id_for(self, fake: Any, country: str, segment: str) -> str | None:
        rng = self.rng
        is_business = segment in ("smb", "enterprise")
        if country != "BR":
            return f"{rng.digits(2)}-{rng.digits(7)}" if is_business else None
        tax_id = fake.cnpj() if is_business else fake.cpf()
        tax_id = tax_id if rng.chance(0.85) else None
        if tax_id and self.mess.hit(2):
            tax_id = tax_id_variant(rng, tax_id)
        return tax_id

    def customer(
        self,
        customer_id: int,
        created_at: datetime,
        emails_in_use: set[str] | None = None,
        locale: str | None = None,
    ) -> Row:
        rng = self.rng
        locale = locale or self.pick_locale()
        country, currency = SUPPORTED_LOCALES[locale]
        fake = self.fakers[locale]
        first, last = fake.first_name(), fake.last_name()
        email = self.unique_email(first, last, country, emails_in_use)
        segment = rng.pick([s for s, _ in SEGMENTS], [w for _, w in SEGMENTS])
        tax_id = self.tax_id_for(fake, country, segment)
        birth = None
        if rng.chance(0.7):
            birth = self.today - timedelta(days=rng.randrange(18 * 365, 80 * 365))
        tags = sorted({rng.pick(CUSTOMER_TAGS) for _ in range(rng.randrange(0, 3))})
        return {
            "customer_id": customer_id,
            "customer_uuid": rng.uuid4(),
            "email": self.mess.email(email),
            "first_name": self.mess.text(first),
            "last_name": self.mess.text(last),
            "phone": fake.phone_number() if rng.chance(0.85) else None,
            "tax_id": tax_id,
            "birth_date": birth,
            "locale": locale,
            "country_code": country,
            "segment": segment,
            "marketing_opt_in": rng.chance(0.45),
            "loyalty_points": rng.randrange(0, 5000) if rng.chance(0.6) else 0,
            "tags": tags,
            "preferences": {
                "language": locale.replace("_", "-"),
                "currency": currency,
                "newsletter": rng.pick(("weekly", "monthly", "never")),
                "channels": sorted(
                    {rng.pick(("email", "sms", "push", "whatsapp")) for _ in range(rng.randrange(1, 3))}
                ),
            },
            "deleted_at": None,
            "created_at": created_at,
            "updated_at": created_at,
        }

    def near_duplicate(
        self, customer_id: int, original: Row, created_at: datetime, emails_in_use: set[str] | None
    ) -> Row:
        """Same person registering again; e-mail differs only by case/whitespace."""
        row = self.customer(customer_id, created_at, locale=original["locale"])
        email = email_variant(self.rng, original["email"])
        while emails_in_use is not None and email in emails_in_use:
            email = email + " "
        if emails_in_use is not None:
            emails_in_use.add(email)
        row.update(
            email=email,
            first_name=original["first_name"].strip(),
            last_name=original["last_name"].strip(),
            tax_id=original["tax_id"],
            birth_date=original["birth_date"],
            tags=["possible_duplicate"],
        )
        return row

    def address(
        self,
        address_id: int,
        customer: Row,
        address_type: str,
        is_default: bool,
        created_at: datetime,
    ) -> Row:
        rng = self.rng
        locale = customer["locale"]
        country = customer["country_code"]
        fake = self.fakers[locale]
        cities = ref.CITIES[country]
        city, state, _, prefix = rng.pick_cum(cities, self._cities[country])
        if country == "BR":
            digits = prefix + rng.digits(8 - len(prefix))
            postal = f"{digits[:5]}-{digits[5:]}"
            complement = rng.pick(("Apto {n}", "Casa {n}", "Bloco {b}, Apto {n}", "Fundos", "Sala {n}"))
            complement = complement.format(n=rng.randrange(1, 300), b=rng.pick("ABCD"))
            district: str | None = fake.bairro()
            complement_p = 0.45
        else:
            postal = prefix + rng.digits(5 - len(prefix))
            if rng.chance(0.1):
                postal = f"{postal}-{rng.digits(4)}"
            complement = fake.secondary_address()
            district = None
            complement_p = 0.25
        return {
            "address_id": address_id,
            "customer_id": customer["customer_id"],
            "address_type": address_type,
            "is_default": is_default,
            "recipient_name": f"{customer['first_name'].strip()} {customer['last_name'].strip()}"
            if rng.chance(0.9)
            else None,
            "street": fake.street_name(),
            "street_number": fake.building_number() if rng.chance(0.97) else None,
            "complement": complement if rng.chance(complement_p) else None,
            "district": district,
            "city": self.mess.city(city),
            "state_code": state.lower() if self.mess.hit(0.3) else state,
            "postal_code": self.mess.postal_code(postal),
            "country_code": country,
            "created_at": created_at,
            "updated_at": created_at,
        }

    def addresses_for(self, next_id: int, customer: Row, created_at: datetime, latest: datetime) -> list[Row]:
        """1-3 addresses: a default shipping one, often a billing one, sometimes a second
        (non-default) shipping address added later, but never after ``latest``."""
        rng = self.rng
        out = [self.address(next_id, customer, "shipping", True, created_at)]
        if rng.chance(0.55):
            out.append(self.address(next_id + len(out), customer, "billing", True, created_at))
        if rng.chance(0.2):
            later = rng.between(created_at, min(latest, created_at + timedelta(days=200)))
            out.append(self.address(next_id + len(out), customer, "shipping", False, later))
        return out
