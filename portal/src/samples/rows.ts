import type { Row } from '../types';

/** The same numbers on every visit, so that a screen can be discussed. */
function randomNumbers(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state * 1664525 + 1013904223) % 4294967296;
    return state / 4294967296;
  };
}

const next = randomNumbers(20261222);
const pick = <T>(items: readonly T[]): T => items[Math.floor(next() * items.length)] as T;
const between = (low: number, high: number) => low + Math.floor(next() * (high - low + 1));
const cents = (value: number) => Math.round(value * 100) / 100;

const FIRST_DAY = Date.UTC(2026, 9, 1);
const day = (offset: number) => new Date(FIRST_DAY + offset * 86_400_000).toISOString().slice(0, 10);

const COUNTRIES = ['Brazil', 'Germany', 'Portugal', 'Spain'] as const;
const PRODUCTS = [
  ['Desk lamp', 'Home', 39.9],
  ['Office chair', 'Home', 189],
  ['Bookshelf', 'Home', 129],
  ['Headphones', 'Electronics', 89.5],
  ['Keyboard', 'Electronics', 59],
  ['Webcam', 'Electronics', 74.9],
  ['Running shoes', 'Sports', 99],
  ['Yoga mat', 'Sports', 24.5],
  ['Water bottle', 'Sports', 17.9],
  ['Rain jacket', 'Clothing', 119],
  ['Wool socks', 'Clothing', 12.5],
  ['Backpack', 'Clothing', 79],
] as const;
const NAMES = ['Ana', 'Bruno', 'Clara', 'David', 'Elena', 'Felix', 'Gabi', 'Hugo', 'Ines', 'Jonas'] as const;

const products: Row[] = PRODUCTS.map(([name, category, price], index) => ({
  product_id: index + 1,
  product_name: name,
  category,
  price,
}));

const customers: Row[] = Array.from({ length: 40 }, (_, index) => {
  const name = NAMES[index % NAMES.length] as string;
  return {
    customer_id: index + 1,
    full_name: `${name} ${String.fromCharCode(65 + (index % 26))}.`,
    email: `${name.toLowerCase()}${index + 1}@example.com`,
    phone: `555-01${String(index).padStart(2, '0')}`,
    segment: pick(['New', 'Regular', 'Regular', 'Loyal']),
    country: pick(COUNTRIES),
    joined_on: day(-between(10, 700)),
  };
});

const warehouses: Row[] = [
  { warehouse_id: 1, warehouse_name: 'Lisbon', capacity: 12000 },
  { warehouse_id: 2, warehouse_name: 'Hamburg', capacity: 20000 },
  { warehouse_id: 3, warehouse_name: 'São Paulo', capacity: 16000 },
];

const campaigns: Row[] = ['Autumn sale', 'Newsletter', 'Black Friday', 'Winter gifts'].map((name, index) => ({
  campaign_id: index + 1,
  campaign_name: name,
  channel: pick(['Email', 'Search', 'Social']),
  cost: between(8, 60) * 100,
  started_on: day(index * 18),
}));

const orders: Row[] = [];
const orderItems: Row[] = [];
const shipments: Row[] = [];
const refunds: Row[] = [];
const invoices: Row[] = [];
for (let id = 1; id <= 180; id += 1) {
  const placed = between(0, 80);
  const status = pick(['delivered', 'delivered', 'delivered', 'shipped', 'paid', 'cancelled']);
  let total = 0;
  const lines = between(1, 3);
  for (let line = 0; line < lines; line += 1) {
    const product = pick(products);
    const quantity = between(1, 3);
    const amount = cents(Number(product.price) * quantity);
    total += amount;
    orderItems.push({
      order_item_id: orderItems.length + 1,
      order_id: id,
      product_id: product.product_id ?? null,
      quantity,
      line_total: amount,
    });
  }
  const customer = pick(customers);
  orders.push({
    order_id: id,
    customer_id: customer.customer_id ?? null,
    campaign_id: next() < 0.4 ? between(1, 4) : null,
    placed_on: day(placed),
    status,
    channel: pick(['Web', 'Web', 'App', 'Store']),
    country: customer.country ?? null,
    total: cents(total),
  });
  if (status !== 'cancelled') {
    invoices.push({
      invoice_id: 9000 + id,
      order_id: id,
      issued_on: day(placed),
      amount: cents(total),
      state: pick(['Paid', 'Paid', 'Paid', 'Open']),
    });
  }
  if (status === 'delivered' || status === 'shipped') {
    const days = between(1, 9);
    shipments.push({
      shipment_id: 5000 + id,
      order_id: id,
      warehouse_id: between(1, 3),
      shipped_on: day(placed + 1),
      delivery_days: status === 'delivered' ? days : null,
      late_deliveries: status === 'delivered' ? Number(days > 6) : null,
    });
  }
  if (status === 'delivered' && next() < 0.15) {
    refunds.push({
      refund_id: 700 + id,
      order_id: id,
      refunded_on: day(placed + between(5, 20)),
      amount: cents(total * pick([0.5, 1])),
      reason: pick(['Damaged', 'Wrong size', 'Changed mind']),
    });
  }
}

const tickets: Row[] = Array.from({ length: 70 }, (_, index) => ({
  ticket_id: 300 + index,
  customer_id: between(1, 40),
  opened_on: day(between(0, 80)),
  topic: pick(['Delivery', 'Payment', 'Product', 'Account']),
  hours_to_answer: between(1, 48),
}));

// Real sources are never clean. These rows are what the rules of a new pipeline find.
tickets.push({ ...(tickets[4] as Row) }, { ...(tickets[11] as Row) });
(tickets[20] as Row).topic = null;
(invoices[8] as Row).amount = -59;
invoices.push({ ...(invoices[30] as Row) });

export const SAMPLE_ROWS: Record<string, Row[]> = {
  products,
  customers,
  warehouses,
  campaigns,
  orders,
  order_items: orderItems,
  shipments,
  refunds,
  invoices,
  tickets,
};
