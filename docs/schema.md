# FocusLens — Schema Decision

## Declared target
FocusLens implements **FOCUS 1.2, core Cost & Usage columns**.
FOCUS 1.2 was ratified 2025-05-29. The FOCUS specification directs implementations
to declare the version they align to; this document is that declaration.

**Why 1.2 core:** the Cost & Usage columns we rely on are stable and effectively
unchanged through 1.3 and 1.4, and 1.2 is exported natively by AWS, Azure, GCP,
and OCI. Targeting a named, widely-supported base turns "we use FOCUS" into a
precise, testable claim.

## Scope
**IN:** the 12 core Cost & Usage columns below — everything the *Understand Usage
& Cost* domain (ingestion, allocation, reporting, anomaly management) needs.

**OUT (deferred, post-MVP):**
- FOCUS 1.3 **Contract Commitment** dataset — commitment / RI / Savings-Plan coverage.
- FOCUS 1.4 **Invoice Detail** + **Billing Period** datasets — invoice reconciliation.
- Discount / rate columns (ListCost, ContractedCost, unit prices) — *Optimize* domain.
- Usage-quantity columns (PricingQuantity/Unit, ConsumedQuantity/Unit) —
  cost views do not need them for the MVP; a one-column add when unit-economics views arrive.
- SubAccountId, SkuId, CommitmentDiscountId, AvailabilityZone, InvoiceId,
  PublisherName — not needed for MVP surfaces.

## The 12 core columns

### Metrics (numbers we sum)
| Column | Feature level | Purpose |
|---|---|---|
| BilledCost | Mandatory, non-null | Cash-basis spend; primary number and reconciliation target. |
| EffectiveCost | Core cost column | Amortized spend; enables actual-vs-amortized normalization. |

### Dimensions (labels we group / filter by)
| Column | Purpose |
|---|---|
| ProviderName | AWS / Azure / GCP; provider filter, multi-cloud. |
| BillingAccountId | Account; allocation grouping and anomaly series key. |
| ServiceName | Billed service; top movers, drill-down. |
| ServiceCategory | Functional grouping; reporting rollups. |
| RegionId | Geography; optional breakdown. |
| ResourceId | Finest granularity; ties spend to a resource. |
| ChargePeriodStart / ChargePeriodEnd | Daily time axis (inclusive start, exclusive end); trends, baseline, z-score. |
| ChargeCategory | Usage / Purchase / Tax / Credit / Adjustment; isolate usage, model credits. |
| Tags | team / environment labels; allocation and coverage %. |
| BillingCurrency | Currency of the cost columns (USD here); makes totals unambiguous. |

## Conventions & notes
- Column IDs are Pascal-case, per FOCUS naming rules.
- FOCUS assigns each column a feature level (Mandatory / Conditional / Optional);
  our set is the mandatory columns plus the few optional ones the Understand
  domain requires.
- Provider-native exports name these fields differently; the normalizer (Step 4)
  maps each provider onto exactly these names, once, at ingestion.
- BilledCost is Mandatory and non-null in FOCUS, which is why the Step 4
  reconciliation test (R2) asserts against it.
