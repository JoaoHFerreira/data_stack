-- Messages of a carrier about a parcel that is not there. A warning, not an error: MySQL does not report the
-- messages that it deletes with their parcel, and that was accepted (cdc/README.md, Limitations).
{{ config(severity="warn", meta={
    "about": "operations.shipment_events",
    "text": "Each message belongs to a parcel that exists",
    "reason": "Some are expected: MySQL does not report the messages that it deletes together with their parcel.",
}) }}

-- The parcels are read first. A parcel that is created in between then has only new messages, which do not count yet:
-- the two tables are written at different moments.
with parcels as (
    select shipment_id from {{ source("operations", "shipments") }}
),

messages as (
    select event_id, shipment_id
    from {{ source("operations", "shipment_events") }}
    where _silver_processed_at < now() - interval 15 minute
)

select messages.event_id
from messages
anti join parcels using (shipment_id)
