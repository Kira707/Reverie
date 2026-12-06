# Reconciliation checks

1. Record original row and unique-key counts for each source.
2. Record usable rows after applying each exclusion.
3. Report matched, unmatched, and multiply matched keys after a join.
4. Recalculate one aggregate directly from the input with independently implemented filtering.
5. Check whether groups partition the population before requiring their totals to add up.
6. If a denominator is zero, explain the absence of a rate.
