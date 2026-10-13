# Replenishment Overview

How ReplenishmentService decides what a customer should reorder.

## The formula

For one product at one warehouse:

    target_qty      = forecast_qty + safety_stock_qty
    recommended_qty = target_qty - stock_qty, but never below 0

Example: stock 20, forecast 80 and safety stock 10 give a target of 90 and a recommendation of 70. If the result is 0, stock already covers the forecast plus safety stock and nothing needs ordering.

## What a run covers

A replenishment run is started for one customer, optionally narrowed to one product and/or one warehouse. The run goes through the customer's replenishment rules; each rule means "this product is planned at this warehouse". The forecast used is the one for the current month in UTC.

## Checks in order

For each rule the service checks the following, in this order, and stops at the first problem:

1. The rule is enabled. Otherwise the rule is skipped with RULE_DISABLED.
2. The product status is ACTIVE. Otherwise PRODUCT_INACTIVE.
3. An inventory row exists for the product and warehouse. Otherwise INVENTORY_NOT_FOUND.
4. A forecast exists for the current month. Otherwise FORECAST_MISSING.
5. At least one active supplier is mapped to the product. Otherwise NO_ELIGIBLE_SUPPLIER.
6. The formula is calculated. A result of 0 is logged as NO_REPLENISHMENT_NEEDED; anything above 0 is saved as a recommendation and logged as RECOMMENDATION_GENERATED.

If replenishment is switched off for the customer in `customer_settings`, the whole run is skipped with REPLENISHMENT_DISABLED and nothing is changed.

## Choosing the supplier

When several suppliers are active for a product, the preferred supplier is chosen first, then the one with the shortest lead time.

## Recommendations are replaced on every run

Each run first deletes the GENERATED recommendations within its scope, then saves the new ones. APPROVED and ORDERED recommendations are never touched. This means the recommendations table always shows the latest run's answer: when a product stops qualifying, its recommendation disappears instead of staying around with stale numbers. Skipped products leave no row behind; the reason for a skip is only in the application log.
