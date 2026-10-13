# Syncora Service Parts Platform: Architecture

Internal document for Syncora Systems Support. Describes the parts of the platform that support engineers investigate.

## Services

The platform is a FastAPI application backed by one MySQL database. The service relevant to most replenishment tickets is **ReplenishmentService**, which decides how much of each spare part every customer should reorder. InventoryService holds stock levels per product and warehouse. Forecasts are produced by a monthly forecast job and stored per product, warehouse and month. Supplier mappings and replenishment rules are customer configuration, maintained by customers in the platform or through configuration imports.

## Customers and tenant separation

Every customer is a separate tenant identified by `customer_id`. Every business and configuration table carries `customer_id`, and every API route is scoped to one customer, for example `/customers/101/inventory`. Product, warehouse and supplier IDs are unique across the whole platform, so product 501 belongs to exactly one customer. Data from one customer must never be shown to another.

## Where the evidence lives

- **Application log** (`logs/application.log`): one key=value line per replenishment decision, with a stable `code` and a `run_id` shared by every line of one run. Skipped recommendations exist only here.
- **Business tables**: `inventory` (stock), `demand_forecasts` (monthly forecasts), `demand_history`, `replenishment_recommendations` (only recommendations that were actually generated).
- **Configuration tables**: `product_suppliers` (which suppliers can supply a product, and whether each mapping is active), `replenishment_rules` (safety stock per product and warehouse), `customer_settings`.
- **Configuration history** (`configuration_changes`): every configuration change with old and new value, source (IMPORT, USER, SYSTEM, ADMIN), who or what made it, and when.
- **Deployments** (`deployments`): every release of a Syncora service. Deployments are platform-wide and apply to all customers.

## Time

All timestamps in the database and the log are UTC, with whole-second precision. A customer's own time zone (in `customer_settings`) is only used for display, so "this morning" in a ticket from Bengaluru means the customer's local morning, which is several hours ahead of UTC.
