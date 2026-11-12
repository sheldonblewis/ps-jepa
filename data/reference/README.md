Reference tables derived from two public datasets by `python -m mm.derive`. The sources themselves are not in the repo.

- `paint_stages.csv`, `paint_links.csv`: chain 23 (SIC 2851, paints) of Willems, S. P. (2008), "Data Set: Real-World Multiechelon Supply Chains Used for Inventory Optimization", *Manufacturing & Service Operations Management* 10(1), 19-23. Stage cost, stage time in days, and daily demand at the end products.
- `vendor_lead_times.csv`: percentiles of days from purchase order to first goods receipt, per vendor with at least 50 order items in a production-material spend area. From van Dongen, B. F. (2019), BPI Challenge 2019, 4TU.ResearchData, CC BY 4.0, https://doi.org/10.4121/uuid:d06aff4b-79f0-45e6-8ec8-e19730c248f1.
