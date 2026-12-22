import type { Column, ColumnType } from '../types';

/** A table in a system of the company, before the platform reads it. */
export interface SourceTable {
  name: string;
  title: string;
  system: string;
  domain: string;
  owner: string;
  meaning: string;
  columns: Omit<Column, 'from'>[];
}

type Extra = { key?: boolean; personal?: boolean };
const col = (name: string, title: string, type: ColumnType, meaning: string, extra: Extra = {}) => ({
  name,
  title,
  type,
  meaning,
  ...extra,
});
const key = { key: true };
const personal = { personal: true };

export const SOURCES: SourceTable[] = [
  {
    name: 'orders',
    title: 'Orders',
    system: 'Online shop',
    domain: 'Sales',
    owner: 'Sales team',
    meaning: 'One row for each order that a customer placed.',
    columns: [
      col('order_id', 'Order', 'number', 'Number of the order', key),
      col('customer_id', 'Customer number', 'number', 'Who placed it'),
      col('campaign_id', 'Campaign number', 'number', 'The campaign that brought the order, if any'),
      col('placed_on', 'Order date', 'date', 'Day the order was placed, in UTC'),
      col('status', 'Order status', 'text', 'Paid, shipped, delivered or cancelled'),
      col('channel', 'Sales channel', 'text', 'Web, app or store'),
      col('country', 'Country', 'text', 'Country the order is sent to'),
      col('total', 'Order value', 'money', 'What the customer pays, in EUR'),
    ],
  },
  {
    name: 'order_items',
    title: 'Order lines',
    system: 'Online shop',
    domain: 'Sales',
    owner: 'Sales team',
    meaning: 'One row for each product in an order.',
    columns: [
      col('order_item_id', 'Order line', 'number', 'Number of the line', key),
      col('order_id', 'Order', 'number', 'The order it belongs to'),
      col('product_id', 'Product number', 'number', 'The product that was sold'),
      col('quantity', 'Quantity', 'number', 'How many pieces'),
      col('line_total', 'Line value', 'money', 'Price times quantity, in EUR'),
    ],
  },
  {
    name: 'products',
    title: 'Products',
    system: 'Online shop',
    domain: 'Sales',
    owner: 'Sales team',
    meaning: 'Everything the shop sells, with its category and price.',
    columns: [
      col('product_id', 'Product number', 'number', 'Number of the product', key),
      col('product_name', 'Product', 'text', 'Name in the shop'),
      col('category', 'Category', 'text', 'Home, electronics, sports or clothing'),
      col('price', 'Price', 'money', 'Price today, in EUR'),
    ],
  },
  {
    name: 'customers',
    title: 'Customers',
    system: 'Online shop',
    domain: 'Customers',
    owner: 'Customer team',
    meaning: 'One row for each person who has an account in the shop.',
    columns: [
      col('customer_id', 'Customer number', 'number', 'Number of the customer', key),
      col('full_name', 'Name', 'text', 'Name of the customer', personal),
      col('email', 'Email', 'text', 'Address used to sign in', personal),
      col('phone', 'Phone', 'text', 'Phone number, if given', personal),
      col('segment', 'Segment', 'text', 'New, regular or loyal'),
      col('country', 'Home country', 'text', 'Country of the account'),
      col('joined_on', 'Joined on', 'date', 'Day the account was created'),
    ],
  },
  {
    name: 'refunds',
    title: 'Refunds',
    system: 'Online shop',
    domain: 'Finance',
    owner: 'Finance team',
    meaning: 'Money given back to a customer. It counts on the day it was paid back.',
    columns: [
      col('refund_id', 'Refund', 'number', 'Number of the refund', key),
      col('order_id', 'Order', 'number', 'The order it belongs to'),
      col('refunded_on', 'Refund date', 'date', 'Day the money was paid back'),
      col('amount', 'Refund value', 'money', 'Money paid back, in EUR'),
      col('reason', 'Reason', 'text', 'Why the customer got the money back'),
    ],
  },
  {
    name: 'campaigns',
    title: 'Campaigns',
    system: 'Online shop',
    domain: 'Marketing',
    owner: 'Marketing team',
    meaning: 'Marketing campaigns, their channel and what they cost.',
    columns: [
      col('campaign_id', 'Campaign number', 'number', 'Number of the campaign', key),
      col('campaign_name', 'Campaign', 'text', 'Name of the campaign'),
      col('channel', 'Campaign channel', 'text', 'Email, search or social'),
      col('cost', 'Campaign cost', 'money', 'What was spent, in EUR'),
      col('started_on', 'Start date', 'date', 'First day of the campaign'),
    ],
  },
  {
    name: 'warehouses',
    title: 'Warehouses',
    system: 'Warehouse system',
    domain: 'Logistics',
    owner: 'Logistics team',
    meaning: 'The places we send orders from.',
    columns: [
      col('warehouse_id', 'Warehouse number', 'number', 'Number of the warehouse', key),
      col('warehouse_name', 'Warehouse', 'text', 'City of the warehouse'),
      col('capacity', 'Capacity', 'number', 'Orders it can hold'),
    ],
  },
  {
    name: 'shipments',
    title: 'Shipments',
    system: 'Warehouse system',
    domain: 'Logistics',
    owner: 'Logistics team',
    meaning: 'One row for each parcel that left a warehouse.',
    columns: [
      col('shipment_id', 'Shipment', 'number', 'Number of the parcel', key),
      col('order_id', 'Order', 'number', 'The order inside'),
      col('warehouse_id', 'Warehouse number', 'number', 'Where it left from'),
      col('shipped_on', 'Shipping date', 'date', 'Day it left the warehouse'),
      col('delivery_days', 'Delivery days', 'number', 'Days until it arrived; empty while on its way'),
      col('late_deliveries', 'Late deliveries', 'number', '1 when it took more than 6 days'),
    ],
  },
  {
    name: 'invoices',
    title: 'Invoices',
    system: 'Accounting',
    domain: 'Finance',
    owner: 'Finance team',
    meaning: 'Invoices sent to customers, and whether they are paid.',
    columns: [
      col('invoice_id', 'Invoice', 'number', 'Number of the invoice', key),
      col('order_id', 'Order', 'number', 'The order it belongs to'),
      col('issued_on', 'Invoice date', 'date', 'Day it was sent'),
      col('amount', 'Invoice value', 'money', 'Amount to pay, in EUR'),
      col('state', 'Payment', 'text', 'Paid or open'),
    ],
  },
  {
    name: 'tickets',
    title: 'Support tickets',
    system: 'Support desk',
    domain: 'Customers',
    owner: 'Customer team',
    meaning: 'Questions and complaints that customers sent to support.',
    columns: [
      col('ticket_id', 'Ticket', 'number', 'Number of the ticket', key),
      col('customer_id', 'Customer number', 'number', 'Who asked'),
      col('opened_on', 'Opened on', 'date', 'Day the ticket was opened'),
      col('topic', 'Topic', 'text', 'Delivery, payment, product or account'),
      col('hours_to_answer', 'Hours to answer', 'number', 'Hours until the first answer'),
    ],
  },
];
