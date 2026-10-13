# Troubleshooting Replenishment

What each ReplenishmentService log code means and what to check. Codes logged at WARN mean a recommendation was skipped; INFO codes are the normal flow.

## RUN_STARTED and RUN_COMPLETED

INFO. The first and last line of every replenishment run. RUN_COMPLETED reports how many recommendations were generated, how many locations needed nothing and how many were skipped. All lines in between share the same `run_id`, so one run can be read as a whole.

## RECOMMENDATION_GENERATED

INFO. A recommendation was saved. The line contains the chosen supplier and the inputs: `stock_qty`, `forecast_qty`, `safety_stock_qty` and `recommended_qty`. Useful as proof that a product was healthy at a given time.

## NO_REPLENISHMENT_NEEDED

INFO. Stock already covers the forecast plus safety stock. Not a problem; no row is saved.

## NO_ELIGIBLE_SUPPLIER

WARN. No active supplier is mapped to the product, so it is skipped at every warehouse. Check the product's supplier mappings, then the configuration history for a recent change to `is_active`. The `supplier` field in the log names the mapped but inactive suppliers. See Supplier Eligibility for how to verify and fix it.

## FORECAST_MISSING

WARN. There is no forecast for the current month (UTC) for this product and warehouse. Usually the monthly forecast job did not run or failed, or a run happened just after the month changed. Check `demand_forecasts` for the current month.

## INVENTORY_NOT_FOUND

WARN. A replenishment rule exists but there is no inventory row for that product and warehouse. Usually a new warehouse or product was set up without stock records.

## PRODUCT_INACTIVE

WARN. The product status is INACTIVE, so it is not planned. Check whether the product was retired on purpose.

## RULE_DISABLED

WARN. The replenishment rule for this product and warehouse is disabled. Check the configuration history for who disabled it.

## REPLENISHMENT_DISABLED

WARN. Replenishment is switched off for the whole customer in `customer_settings`, so the run changed nothing.

## Deployment or configuration change: which one caused it

When a problem starts shortly after both a deployment and a configuration change, use the log to separate them. Find the last run that worked (RECOMMENDATION_GENERATED for the product) and the first run that failed. A cause must lie between those two runs. A deployment that happened before the last working run cannot be the cause, because replenishment still worked after it. A configuration change between the last working run and the first failed run, touching the field the failure points to, is the likely cause. Deployments apply to every customer, so a deployment fault would usually show up for other customers too.
