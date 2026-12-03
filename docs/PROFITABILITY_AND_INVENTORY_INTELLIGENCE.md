# Product profitability, inventory capital and replenishment

## Cost provenance

Each procurement goods receipt creates a cost layer linked to its exact receipt, purchase-order line, batch and warehouse. The layer snapshots the PO line's unit acquisition price and PO currency. When a sales fulfilment dispatches a batch, the system consumes the oldest available cost layers for that same organization, warehouse and batch (receipt-layer FIFO) and records cost allocations against the exact fulfilment line. Both stock dispatch and cost-layer consumption occur inside the same sales transaction. Cost layers are created by the procurement/business schema so goods-receipt workflows remain valid even in deployments or tests that instantiate the business module without the sales module. The sales module adds the fulfilment allocation ledger on top of that shared cost-layer foundation.

This is distinct from FEFO inventory allocation: stock selection remains expiry-first, while cost valuation consumes the receipt cost layers for the selected batch in receipt insertion order. Fulfilment history also preserves the original allocation sequence so audit views display the same FEFO pick order as the dispatch transaction.

If stock entered the system without a procurement goods receipt, the dispatch is allowed operationally but its cost allocation is marked uncosted. Reports expose that gap instead of inventing a purchase price. Reusing the same batch across multiple purchase receipts is supported, including different receipt costs.

## Landed-cost recording

The finance workflow can attach additional acquisition costs to an exact goods receipt:
- freight;
- insurance;
- customs;
- cold-chain;
- handling;
- other documented inbound costs.

Use `POST /business/finance/goods-receipts/{receipt_id}/landed-costs` with a positive integer amount in minor currency units, the receipt purchase currency, source reference, description, category and idempotency key. Read the audit statement with `GET /business/finance/goods-receipts/{receipt_id}/landed-costs`.

Controls:
- The adjustment is organization-scoped and requires finance management permission.
- The adjustment currency must exactly match the receipt purchase currency; no implicit FX is applied.
- The source reference and explanatory description are mandatory.
- Idempotency is bound to the exact receipt and payload.
- Costs can only be recorded while the entire receipt layer remains undispatched. This prevents silently rewriting historical COGS after units have left inventory.
- Amounts are allocated across the receipt quantity using cumulative integer arithmetic. This preserves the exact total minor-unit amount even when it cannot be evenly divided per unit.
- On fulfilment, the proportional landed-cost share follows the exact cost layer and is stored against the fulfilment allocation. Remaining inventory capital includes only the unconsumed share.

This is a receipt-level allocation model: a goods receipt represents one batch and one warehouse. It does not yet allocate a single freight invoice across multiple receipts, products, shipments or purchase currencies. Such multi-receipt allocation requires an explicit documented basis (weight, volume, value or quantity) and a reviewable allocation batch.

## Profitability

`GET /business/finance/profitability` reports:
- realized shipped quantity and sales revenue by product and customer;
- acquisition cost allocated from the exact dispatched batch receipts;
- gross profit and gross margin basis points only where sales and acquisition currencies match and all shipped units are costed;
- an explicit uncosted/FX quantity when costs are missing or currencies differ.

Currency conversion is intentionally not guessed. If a cost layer is denominated in a different currency from the sale, the report shows the cost currency and marks gross margin as not comparable. Revenue is allocated proportionally to each fulfilled unit, so multiple cost layers do not duplicate revenue.

## Inventory capital

`GET /business/finance/inventory-capital` values remaining receipt cost layers by product and currency. It also compares costed layer quantity with on-hand inventory and exposes uncosted or reconciliation quantity. This helps identify stock that entered outside controlled procurement or requires reconciliation.

## Demand and replenishment baseline

`GET /business/finance/replenishment?window_days=90&lead_time_days=30&safety_stock_days=14` estimates average daily demand from actual fulfilled units, not placed orders. It calculates:
- average daily shipped quantity over the selected trailing window;
- available inventory after reservations;
- days of cover;
- reorder point = average daily demand × (lead time + safety stock);
- suggested reorder quantity = max(0, reorder point − available stock).

The default is a transparent run-rate baseline, not a statistical or machine-learning forecast. Lead time and safety stock are request parameters, not yet validated SKU-specific supplier master data. Seasonality, promotions, stock-outs, tender cycles and substitution effects are not modelled.

## Scope and limitations

The current acquisition cost is the PO line unit price only. It excludes freight, insurance, customs duties, handling, cold-chain costs, rebates, supplier discounts, tax and overhead. No landed-cost allocation or currency conversion is performed. Therefore the output is **gross acquisition contribution**, not statutory gross margin or net profit.

Customer returns, write-offs, damaged goods, supplier credits, credit notes and cost revaluation are not yet integrated into this valuation path. Historical fulfilments before cost-layer activation may appear as uncosted. Manual stock adjustments/receipts without procurement provenance are visible as reconciliation differences.

All money remains integer minor units and all data is organization-scoped. Reports require finance read permission. Before financial decisions rely on these outputs, validate purchase data, reconcile stock, configure supplier lead times, add landed costs and FX policy, and review results with finance operations.
