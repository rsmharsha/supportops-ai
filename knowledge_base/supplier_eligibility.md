# Supplier Eligibility

Which suppliers ReplenishmentService may recommend ordering from, and what to do when none qualify.

## The rule

A supplier is eligible for a product only if a row in `product_suppliers` maps that supplier to the product for the same customer and the mapping has `is_active = 1`. Inactive mappings are kept for history but are ignored by replenishment. Eligibility is per product, not per warehouse: deactivating a supplier for a product removes it at every warehouse where that product is planned.

## What happens when no supplier is eligible

If every supplier mapped to a product is inactive, or no supplier is mapped at all, the product is skipped at every warehouse with NO_ELIGIBLE_SUPPLIER. The log line lists the mapped but inactive suppliers in its `supplier` field, for example `supplier=8001`. No recommendation row is saved, so the product simply disappears from the customer's recommendations. Warehouses where stock was already sufficient are affected too, but customers usually only notice where stock is low.

## How mappings change

Mappings change in three ways: a customer edits them in the platform (change source USER), a customer uploads a supplier configuration file (change source IMPORT, with the file name in `changed_by`), or Syncora staff change them (ADMIN or SYSTEM). Every change is recorded in `configuration_changes` with `entity_type = PRODUCT_SUPPLIER`, the `product_supplier_id` as `entity_id`, the field name, and old and new values. Imports are the most common cause of unexpected deactivations, because a file that omits or marks a supplier as inactive turns the mapping off without anyone looking at the product.

## Verifying a deactivation

1. Look up the product's supplier mappings and confirm which ones are inactive.
2. Find the matching change in `configuration_changes` and note its time, source and `changed_by`.
3. Compare that time with the replenishment runs in the log: the last run that generated a recommendation should be before the change, and the first run with NO_ELIGIBLE_SUPPLIER after it.

## Reactivating a supplier

A deactivation made by the customer, for example through their own import, may have been intentional. Before changing it back, confirm with the customer that the deactivation was a mistake. If it was unintended, set `is_active = 1` on that mapping and rerun replenishment for the product; the recommendation should come back with the expected quantity. If the deactivation was intentional, for example because the supplier was dropped, do not reactivate it: map an alternative active supplier for the product instead.
