"""Static reference data for the fictional retailer "Lumen Retail".

Everything here is plain data (no randomness): category tree, product vocabulary,
brands, cities, warehouses, carriers, payment rules, coupons.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class SubCategory:
    name: str
    nouns: tuple[str, ...]
    price_usd: tuple[float, float]
    weight_kg: tuple[float, float]


@dataclass(frozen=True)
class TopCategory:
    code: str  # 3 letters, also the SKU prefix
    name: str
    adjectives: tuple[str, ...]
    children: tuple[SubCategory, ...]


CATEGORIES: tuple[TopCategory, ...] = (
    TopCategory(
        "ELE",
        "Electronics",
        ("Pro", "Ultra", "Smart", "Wireless", "Compact", "Max"),
        (
            SubCategory("Smartphones", ("Smartphone", "Phone"), (180, 1200), (0.15, 0.25)),
            SubCategory("Laptops", ("Laptop", "Notebook", "Ultrabook"), (450, 2400), (1.1, 2.6)),
            SubCategory("Audio", ("Headphones", "Earbuds", "Speaker", "Soundbar"), (25, 420), (0.05, 3.5)),
            SubCategory(
                "Accessories",
                ("Charger", "Power Bank", "USB-C Cable", "Phone Case", "Mouse"),
                (8, 90),
                (0.03, 0.4),
            ),
        ),
    ),
    TopCategory(
        "HOM",
        "Home & Kitchen",
        ("Classic", "Modern", "Essential", "Premium", "Nordic"),
        (
            SubCategory(
                "Cookware", ("Frying Pan", "Saucepan", "Knife Set", "Dutch Oven"), (18, 260), (0.4, 6.0)
            ),
            SubCategory(
                "Furniture", ("Desk Chair", "Bookshelf", "Side Table", "Desk"), (60, 780), (4.0, 35.0)
            ),
            SubCategory("Bedding", ("Duvet", "Pillow", "Sheet Set", "Blanket"), (15, 220), (0.5, 3.0)),
            SubCategory("Decor", ("Lamp", "Vase", "Wall Clock", "Picture Frame"), (9, 150), (0.2, 4.0)),
        ),
    ),
    TopCategory(
        "FAS",
        "Fashion",
        ("Slim", "Relaxed", "Everyday", "Urban", "Vintage"),
        (
            SubCategory(
                "Men's Clothing", ("T-Shirt", "Jeans", "Jacket", "Polo Shirt"), (12, 180), (0.2, 1.2)
            ),
            SubCategory("Women's Clothing", ("Dress", "Blouse", "Skirt", "Cardigan"), (14, 210), (0.2, 1.0)),
            SubCategory("Shoes", ("Sneakers", "Boots", "Sandals", "Loafers"), (25, 240), (0.5, 1.8)),
            SubCategory("Bags", ("Backpack", "Tote Bag", "Wallet", "Duffel Bag"), (10, 320), (0.1, 1.6)),
        ),
    ),
    TopCategory(
        "SPO",
        "Sports & Outdoors",
        ("Trail", "Active", "Endurance", "Peak", "Aero"),
        (
            SubCategory(
                "Fitness",
                ("Yoga Mat", "Dumbbell Set", "Resistance Bands", "Kettlebell"),
                (10, 260),
                (0.3, 20.0),
            ),
            SubCategory(
                "Cycling",
                ("Bike Helmet", "Bike Light", "Cycling Gloves", "Water Bottle"),
                (8, 190),
                (0.1, 0.8),
            ),
            SubCategory(
                "Camping", ("Tent", "Sleeping Bag", "Headlamp", "Camping Stove"), (12, 420), (0.1, 5.0)
            ),
            SubCategory(
                "Team Sports", ("Football", "Basketball", "Shin Guards", "Jersey"), (10, 120), (0.2, 0.9)
            ),
        ),
    ),
    TopCategory(
        "BEA",
        "Beauty & Health",
        ("Pure", "Daily", "Gentle", "Radiant", "Fresh"),
        (
            SubCategory("Skincare", ("Moisturizer", "Serum", "Sunscreen", "Cleanser"), (6, 95), (0.05, 0.4)),
            SubCategory(
                "Haircare", ("Shampoo", "Conditioner", "Hair Dryer", "Hair Oil"), (5, 160), (0.1, 1.0)
            ),
            SubCategory("Fragrances", ("Eau de Parfum", "Body Mist", "Cologne"), (18, 210), (0.1, 0.5)),
            SubCategory(
                "Supplements", ("Multivitamin", "Whey Protein", "Omega 3", "Collagen"), (9, 80), (0.1, 2.2)
            ),
        ),
    ),
    TopCategory(
        "TOY",
        "Toys & Games",
        ("Junior", "Deluxe", "Mini", "Classic", "Galaxy"),
        (
            SubCategory("Board Games", ("Board Game", "Card Game", "Puzzle"), (9, 85), (0.2, 2.0)),
            SubCategory(
                "Building Sets", ("Building Set", "Construction Kit", "Robot Kit"), (12, 260), (0.3, 3.0)
            ),
            SubCategory("Dolls & Figures", ("Action Figure", "Doll", "Plush Toy"), (7, 90), (0.1, 1.0)),
            SubCategory(
                "Outdoor Play", ("Scooter", "Kite", "Water Blaster", "Trampoline"), (9, 420), (0.2, 30.0)
            ),
        ),
    ),
    TopCategory(
        "BOO",
        "Books & Media",
        ("Collected", "Illustrated", "Complete", "Pocket", "Annotated"),
        (
            SubCategory("Fiction", ("Novel", "Short Stories", "Thriller"), (6, 40), (0.2, 0.9)),
            SubCategory(
                "Non-fiction", ("Cookbook", "Biography", "Travel Guide", "History Book"), (8, 60), (0.3, 1.5)
            ),
            SubCategory("Comics", ("Graphic Novel", "Manga Volume", "Comic Omnibus"), (6, 70), (0.2, 1.6)),
            SubCategory("Music", ("Vinyl Record", "CD Box Set", "Songbook"), (10, 90), (0.1, 1.2)),
        ),
    ),
    TopCategory(
        "GRO",
        "Grocery & Pets",
        ("Organic", "Gourmet", "Natural", "Select", "Farm"),
        (
            SubCategory(
                "Coffee & Tea",
                ("Coffee Beans", "Ground Coffee", "Green Tea", "Coffee Capsules"),
                (5, 45),
                (0.1, 1.0),
            ),
            SubCategory(
                "Snacks", ("Granola", "Dark Chocolate", "Trail Mix", "Protein Bar Box"), (3, 30), (0.1, 1.0)
            ),
            SubCategory("Pet Food", ("Dog Food", "Cat Food", "Pet Treats"), (6, 95), (0.3, 15.0)),
            SubCategory(
                "Pet Accessories", ("Pet Bed", "Leash", "Scratching Post", "Pet Bowl"), (6, 140), (0.1, 8.0)
            ),
        ),
    ),
)

BRANDS: tuple[str, ...] = (
    "Nordwind",
    "Aurora",
    "Kestrel",
    "Vela",
    "Monarca",
    "Brisa",
    "Lumen Basics",
    "Atlas",
    "Caravela",
    "Ipê",
    "Redwood",
    "Halcyon",
    "Solstice",
    "Tupi",
    "Graphite",
    "Juniper",
    "Orla",
    "Pampa",
    "Quill",
    "Sertão",
    "Tidewater",
    "Umbra",
    "Vértice",
    "Willow & Co",
    "Zênite",
)

COLORS = ("black", "white", "blue", "red", "green", "grey", "beige", "navy", "pink", "yellow")
MATERIALS = ("cotton", "polyester", "steel", "aluminium", "wood", "plastic", "glass", "leather", "bamboo")
SIZES = ("XS", "S", "M", "L", "XL")
PRODUCT_TAGS = ("bestseller", "new", "eco", "gift_idea", "exclusive", "bundle", "clearance")

#: (city, state, weight, postal prefix) -- weights roughly follow metro population.
CITIES: dict[str, tuple[tuple[str, str, float, str], ...]] = {
    "BR": (
        ("São Paulo", "SP", 22, "0"),
        ("Rio de Janeiro", "RJ", 13, "2"),
        ("Belo Horizonte", "MG", 6, "30"),
        ("Brasília", "DF", 5, "70"),
        ("Salvador", "BA", 4, "40"),
        ("Fortaleza", "CE", 4, "60"),
        ("Curitiba", "PR", 4, "80"),
        ("Recife", "PE", 4, "50"),
        ("Porto Alegre", "RS", 4, "90"),
        ("Goiânia", "GO", 3, "74"),
        ("Manaus", "AM", 3, "69"),
        ("Belém", "PA", 2, "66"),
        ("Campinas", "SP", 3, "13"),
        ("Florianópolis", "SC", 2, "88"),
        ("Vitória", "ES", 2, "29"),
        ("São Luís", "MA", 1.5, "65"),
        ("Natal", "RN", 1.5, "59"),
        ("João Pessoa", "PB", 1.5, "58"),
        ("Maceió", "AL", 1.2, "57"),
        ("Ribeirão Preto", "SP", 1.2, "14"),
        ("Uberlândia", "MG", 1.0, "38"),
    ),
    "US": (
        ("New York", "NY", 20, "100"),
        ("Los Angeles", "CA", 13, "900"),
        ("Chicago", "IL", 9, "606"),
        ("Houston", "TX", 7, "770"),
        ("Phoenix", "AZ", 5, "850"),
        ("Philadelphia", "PA", 6, "191"),
        ("San Antonio", "TX", 3, "782"),
        ("San Diego", "CA", 3, "921"),
        ("Dallas", "TX", 7, "752"),
        ("Austin", "TX", 2.5, "787"),
        ("Seattle", "WA", 4, "981"),
        ("Denver", "CO", 3, "802"),
        ("Boston", "MA", 5, "021"),
        ("Atlanta", "GA", 6, "303"),
        ("Miami", "FL", 6, "331"),
        ("Portland", "OR", 2.5, "972"),
        ("Nashville", "TN", 2, "372"),
        ("Minneapolis", "MN", 3, "554"),
        ("Charlotte", "NC", 2.5, "282"),
        ("Columbus", "OH", 2, "432"),
        ("Detroit", "MI", 4, "482"),
    ),
}


@dataclass(frozen=True)
class WarehouseRef:
    code: str
    name: str
    city: str
    state: str
    country: str
    timezone: str
    capacity: int


#: Alternating countries so any prefix of the list covers both.
WAREHOUSES: tuple[WarehouseRef, ...] = (
    WarehouseRef(
        "BR-SP-01", "Cajamar Fulfilment Center", "Cajamar", "SP", "BR", "America/Sao_Paulo", 250_000
    ),
    WarehouseRef("US-NJ-01", "Edison Fulfilment Center", "Edison", "NJ", "US", "America/New_York", 300_000),
    WarehouseRef(
        "BR-MG-01", "Extrema Distribution Center", "Extrema", "MG", "BR", "America/Sao_Paulo", 180_000
    ),
    WarehouseRef("US-TX-01", "Dallas Distribution Center", "Dallas", "TX", "US", "America/Chicago", 260_000),
    WarehouseRef("BR-PE-01", "Recife Regional Hub", "Recife", "PE", "BR", "America/Recife", 90_000),
    WarehouseRef(
        "US-CA-01", "Ontario Fulfilment Center", "Ontario", "CA", "US", "America/Los_Angeles", 280_000
    ),
    WarehouseRef("BR-RS-01", "Gravataí Regional Hub", "Gravataí", "RS", "BR", "America/Sao_Paulo", 80_000),
    WarehouseRef("US-GA-01", "Atlanta Regional Hub", "Atlanta", "GA", "US", "America/New_York", 120_000),
    WarehouseRef("BR-PR-01", "Curitiba Cross-dock", "Curitiba", "PR", "BR", "America/Sao_Paulo", 60_000),
    WarehouseRef("US-IL-01", "Joliet Cross-dock", "Joliet", "IL", "US", "America/Chicago", 70_000),
    WarehouseRef("BR-BA-01", "Camaçari Cross-dock", "Camaçari", "BA", "BR", "America/Bahia", 50_000),
    WarehouseRef("US-WA-01", "Kent Cross-dock", "Kent", "WA", "US", "America/Los_Angeles", 65_000),
)

#: country -> ((carrier, weight), ...)
CARRIERS_BY_COUNTRY: dict[str, tuple[tuple[str, float], ...]] = {
    "BR": (("correios", 55), ("jadlog", 25), ("loggi", 20)),
    "US": (("ups", 40), ("fedex", 35), ("usps", 25)),
}

#: country -> ((method, weight), ...)
PAYMENT_METHODS: dict[str, tuple[tuple[str, float], ...]] = {
    "BR": (("credit_card", 45), ("pix", 32), ("boleto", 11), ("debit_card", 7), ("gift_card", 5)),
    "US": (("credit_card", 66), ("debit_card", 14), ("paypal", 15), ("gift_card", 5)),
}

PAYMENT_PROVIDERS: dict[tuple[str, str], tuple[str, ...]] = {
    ("BR", "credit_card"): ("adyen", "pagseguro"),
    ("BR", "debit_card"): ("adyen", "pagseguro"),
    ("BR", "pix"): ("pagseguro", "mercadopago"),
    ("BR", "boleto"): ("pagseguro",),
    ("BR", "gift_card"): ("internal",),
    ("US", "credit_card"): ("stripe", "adyen"),
    ("US", "debit_card"): ("stripe",),
    ("US", "paypal"): ("paypal",),
    ("US", "gift_card"): ("internal",),
}

CARD_BRANDS: dict[str, tuple[tuple[str, float], ...]] = {
    "BR": (("visa", 40), ("mastercard", 42), ("elo", 12), ("amex", 6)),
    "US": (("visa", 52), ("mastercard", 28), ("amex", 15), ("discover", 5)),
}

PAYMENT_FAILURE_REASONS = (
    "insufficient_funds",
    "card_declined",
    "expired_card",
    "fraud_suspected",
    "processing_error",
    "pix_expired",
)

#: code -> (kind, value): pct discount or free shipping. ``only_country`` limits usage.
COUPONS: dict[str, tuple[str, Decimal, str | None]] = {
    "WELCOME10": ("pct", Decimal("0.10"), None),
    "SAVE15": ("pct", Decimal("0.15"), None),
    "VIP5": ("pct", Decimal("0.05"), None),
    "BLACKFRIDAY20": ("pct", Decimal("0.20"), None),
    "FRETEGRATIS": ("free_shipping", Decimal("0"), "BR"),
    "FREESHIP": ("free_shipping", Decimal("0"), "US"),
}

#: Sales tax added on top of prices (US); Brazilian prices already include taxes.
TAX_RATES: dict[str, Decimal] = {"BR": Decimal("0"), "US": Decimal("0.0725")}

#: (free shipping threshold, tiers by weight kg -> price)
SHIPPING_RULES: dict[str, tuple[Decimal, tuple[tuple[float, Decimal], ...]]] = {
    "BR": (Decimal("299.00"), ((2, Decimal("19.90")), (10, Decimal("29.90")), (1e9, Decimal("49.90")))),
    "US": (Decimal("75.00"), ((2, Decimal("5.99")), (10, Decimal("8.99")), (1e9, Decimal("14.99")))),
}

#: Approximate BRL per USD used to derive BRL list prices.
FX_BRL_PER_USD = 5.2

ORDER_CHANNELS = (("web", 52), ("mobile_app", 35), ("marketplace", 10), ("call_center", 3))

CANCEL_REASONS = (
    "customer_request",
    "changed_mind",
    "found_better_price",
    "delivery_too_slow",
    "duplicate_order",
)

ORDER_NOTES = (
    "Please leave the package with the doorman",
    "Deixar na portaria",
    "Gift - please do not include the invoice",
    "Presente, não enviar nota fiscal junto",
    "Call before delivery",
    "Ligar antes de entregar",
    "Fragile!!",
    "entregar após 18h",
    "Ring the bell twice",
)

SHIPMENT_EXCEPTIONS = (
    "Recipient not available - new attempt scheduled",
    "Destinatário ausente - nova tentativa",
    "Address incomplete - contacting customer",
    "Weather delay",
    "Package held at sorting facility",
)

REFUND_NOTES = (
    "Item arrived damaged",
    "Produto chegou quebrado",
    "Wrong size",
    "Tamanho errado",
    "Customer changed mind",
    "Late delivery compensation",
    None,
)
