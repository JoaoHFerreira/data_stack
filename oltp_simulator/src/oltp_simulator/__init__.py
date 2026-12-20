"""OLTP source simulator.

A fictional mid-size retailer ("Lumen Retail") whose systems are split across two
databases, like in real companies:

* PostgreSQL ``commerce`` (schemas ``crm`` and ``sales``): customers, catalogue,
  prices, orders, payments, refunds.
* MySQL ``operations``: suppliers, warehouses, inventory, stock movements,
  purchase orders, shipments and carrier events.

The two databases only share *business keys* (product SKUs, order ids/numbers),
never foreign keys. See README.md for the data model.
"""

__version__ = "0.1.0"
