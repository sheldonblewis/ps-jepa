"""Ground truth computed from raw.db + the handbook, independently of mm/twin.py."""
import math
import sqlite3


class Facts:
    def __init__(self, raw_db):
        self.db = sqlite3.connect(f"file:{raw_db}?mode=ro", uri=True)
        cols = [d[0] for d in self.db.execute('SELECT * FROM production_units LIMIT 1').description]
        self.columns = cols[1:]  # first column is Date
        groups = {}
        for node, grp, _ in self.db.execute('SELECT "Node", "Group", "Sub-Group" FROM product_groups'):
            groups.setdefault(node, grp)
        self.group_of = {c: groups.get(c[:-2] if c.endswith(".1") else c) for c in self.columns}
        self.sku_of = {c: (c[:-2] + "-B" if c.endswith(".1") else c) for c in self.columns}
        self.col_of = {v: k for k, v in self.sku_of.items()}
        self._series = {}

    def series(self, table, sku):
        key = (table, sku)
        if key not in self._series:
            col = self.col_of[sku]
            self._series[key] = [
                r[0] for r in self.db.execute(f'SELECT CAST("{col}" AS REAL) FROM "{table}" ORDER BY "Date"')
            ]
        return self._series[key]

    @staticmethod
    def _opening(inflow, outflow):
        bal = low = 0.0
        for a, b in zip(inflow, outflow):
            bal += a - b
            low = min(low, bal)
        return -low

    def unit_weight(self, sku):
        units, tons = self.series("production_units", sku), self.series("production_weight_tons", sku)
        ratios = sorted(t / u for u, t in zip(units, tons) if u > 0 and t > 0)
        return ratios[len(ratios) // 2] if ratios else None

    def position(self, sku, accepted=0.0):
        P, I = self.series("production_units", sku), self.series("factory_issue_units", sku)
        D, O = self.series("delivery_to_distributor_units", sku), self.series("sales_order_units", sku)
        factory = self._opening(P, I) + sum(P) - sum(I)
        storage = self._opening(I, D) + sum(I) - sum(D)
        backlog = self._opening(O, D) + sum(O) - sum(D) + accepted
        demand, production = sum(O[-28:]) / 28, sum(P[-28:]) / 28
        available = factory + storage - backlog
        return {
            "factory": factory, "storage": storage, "backlog": backlog, "available": available,
            "demand": demand, "production": production,
            "cover": available / demand if demand > 0 else None,
        }

    def skus_in(self, grp):
        return [self.sku_of[c] for c in self.columns if self.group_of[c] == grp]

    def capacity(self, grp):
        cols = [self.col_of[s] for s in self.skus_in(grp)]
        expr = " + ".join(f'CAST("{c}" AS REAL)' for c in cols)
        daily = [r[0] for r in self.db.execute(f'SELECT {expr} FROM production_weight_tons ORDER BY "Date"')]
        weekly = sorted(sum(daily[i:i + 7]) / 7 for i in range(len(daily) - 6))
        return weekly[min(len(weekly) - 1, math.floor(0.95 * len(weekly)))]

    def load(self, grp):
        return sum(self.position(s)["production"] * (self.unit_weight(s) or 0) for s in self.skus_in(grp))

    def spare(self, grp):
        return max(0.0, self.capacity(grp) - self.load(grp))

    def lowest_cover(self, grp):
        covers = [(self.position(s)["cover"], s) for s in self.skus_in(grp) if self.position(s)["cover"] is not None]
        return min(covers)[1]

    def feasible(self, sku, qty, due, accepted=0.0, downtime=(), horizon=14):
        """downtime: iterable of (from_day, to_day, capacity_fraction) for this SKU's group."""
        pos = self.position(sku, accepted)
        w = self.unit_weight(sku)
        spare_units = self.spare(self.group_of[self.col_of[sku]]) / w if w else 0.0
        net, made = pos["available"], 0.0
        for day in range(1, horizon + 1):
            frac = min([f for a, b, f in downtime if a <= day <= b] or [1.0])
            net += pos["production"] * frac - pos["demand"]
            if day <= due and frac == 1.0:
                step = min(spare_units, qty - made)
                made += step
                net += step
            if day == due:
                net -= qty
            if net < 0:
                return False
        return True
