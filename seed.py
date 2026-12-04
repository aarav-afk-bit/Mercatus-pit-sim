"""Default game data. Real figures come from the Mercatus workbook (5 countries, 10 commodities);
the other 20 countries and the 2 extra commodities are generated placeholders that the coordinator
can edit from the UI (or replace via Excel import)."""
import json, math, random, os

HERE = os.path.dirname(os.path.abspath(__file__))
X = json.load(open(os.path.join(HERE, "seed_excel.json")))

EXTRA_COUNTRIES = [
    "Faloria", "Galdora", "Helvara", "Ishmar", "Jorvik", "Kaldera", "Lumeria", "Mordavia",
    "Nerathia", "Orvania", "Pellaria", "Quillon", "Rhovan", "Sylvaris", "Tarvos", "Uldoria",
    "Valkora", "Wynmoor", "Xanthea", "Yarrowen",
]
# two extra commodities (placeholders): name, sector, pollution/unit, base world-average cost, targets R1-R3
EXTRA_COMMS = [("Silver", "Mining & metals", 4, 900, 60), ("Copper", "Mining & metals", 5, 1300, 90)]

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def make_codes(n, rng):
    seen, out = set(), []
    while len(out) < n:
        c = "".join(rng.choice(CODE_ALPHABET) for _ in range(5))
        if c not in seen:
            seen.add(c); out.append(c)
    return out


def auto_assign(grid, countries, comms, avg, per_country, rng):
    """balanced assignment: every country gets `per_country` commodities (cheapest relative to world average first),
    no commodity gets more than ceil(total/len(comms)) producers, and every commodity gets at least 2."""
    import math
    cap = math.ceil(len(countries) * per_country / len(comms))
    cnt = {c: 0 for c in comms}
    out = {k: [] for k in countries}
    order = list(countries); rng.shuffle(order)
    for _round in range(per_country):
        for k in order:
            cands = sorted((c for c in comms if c not in out[k] and cnt[c] < cap), key=lambda c: grid[k][c] / avg[c])
            if not cands:
                cands = [c for c in comms if c not in out[k]]
            pick = cands[0]
            out[k].append(pick); cnt[pick] += 1
    # repair: every commodity needs >= 2 producers
    for c in comms:
        while cnt[c] < 2:
            k = min((k for k in countries if c not in out[k]), key=lambda k: grid[k][c] / avg[c])
            # swap out that country's most-produced other commodity
            drop = max(out[k], key=lambda d: cnt[d])
            out[k].remove(drop); cnt[drop] -= 1
            out[k].append(c); cnt[c] += 1
    return {k: sorted(v, key=comms.index) for k, v in out.items()}


def xl_round(x):
    return int(math.floor(round(x, 6) + 0.5))


def build_default(seed=2025):
    rng = random.Random(seed)
    comms = list(X["comms"]) + [e[0] for e in EXTRA_COMMS]
    sectors = list(X["sector"]) + [e[1] for e in EXTRA_COMMS]
    poll = list(X["poll"]) + [e[2] for e in EXTRA_COMMS]
    countries = list(X["countries"]) + EXTRA_COUNTRIES
    real = set(X["countries"])

    # ---- world average base cost per commodity (from the 5 real countries)
    avg = {}
    for j, c in enumerate(X["comms"]):
        avg[c] = sum(X["base"][k][c] for k in X["countries"]) / 5.0
    for e in EXTRA_COMMS:
        avg[e[0]] = float(e[3])

    gen = {r: dict(X["gen"][r]) for r in "1234"}
    for r in "1234":
        for e in EXTRA_COMMS:
            gen[r][e[0]] = 1.0

    def pick_strong(prev):
        """two strongest commodities, different sectors, not in prev"""
        while True:
            a, b = rng.sample(range(len(comms)), 2)
            if sectors[a] == sectors[b]:
                continue
            if comms[a] in prev or comms[b] in prev:
                continue
            return {comms[a], comms[b]}

    # ---- price matrices per round
    prices = {"1": {}, "2": {}, "3": {}}
    adj2 = {}  # country-specific R2 adjustment (feeds the seeded news)
    for k in countries:
        if k in real:
            base = {c: float(X["base"][k][c]) for c in X["comms"]}
            for e in EXTRA_COMMS:  # generated for the 2 extra commodities
                base[e[0]] = None
            # extras for real countries: random factor
            for e in EXTRA_COMMS:
                base[e[0]] = round(avg[e[0]] * rng.uniform(0.9, 1.25))
            prices["1"][k] = {c: int(round(base[c])) for c in comms}
            a2 = {c: X["adj"]["2"][k][c] for c in X["comms"]}
            a3 = {c: X["adj"]["3"][k][c] for c in X["comms"]}
            for e in EXTRA_COMMS:
                a2[e[0]] = 1.0; a3[e[0]] = 1.0
            prices["2"][k] = None
            adj2[k] = a2
            prices["3"][k] = {c: xl_round(base[c] * gen["3"][c] * a3[c]) for c in comms}
        else:
            s1 = pick_strong(set())
            s2 = pick_strong(s1)
            s3 = pick_strong(s2)
            base = {}
            for c in comms:
                base[c] = avg[c] * (0.5 if c in s1 else rng.uniform(0.95, 1.25))
            prices["1"][k] = {c: int(round(base[c])) for c in comms}
            a2 = {c: (round(0.45 * avg[c] / (base[c] * gen["2"][c]), 2) if c in s2 else (1.0 if c not in s1 else round(1.1 * avg[c] / (base[c] * gen["2"][c]), 2)))
                  for c in comms}
            adj2[k] = a2
            prices["3"][k] = {c: xl_round(avg[c] * gen["3"][c] * (0.5 if c in s3 else (1.1 if c in s2 else rng.uniform(0.95, 1.25)))) for c in comms}
    # R2 start prices = R1 prices (the news flashes create the change)
    prices["2"] = {k: dict(prices["1"][k]) for k in countries}

    # ---- seeded news (Round 2). General effects + country-specific shifts
    n1 = {"Wheat": 1.25, "Animal livestock": 1.10, "Cotton": 1.10}
    n2 = {"Steel": 1.10, "Cement": 1.10, "Coal": 1.10, "Oil": 1.05, "Textiles": 1.05, "Automobiles": 1.05}
    news = [
        dict(headline="BREAKING: Black Sea shipping crisis disrupts grain routes",
             body="Insurers pull cover on Black Sea transits. Grain, cotton and livestock-feed shipments are delayed; "
                  "expect production costs of farm goods to climb everywhere.",
             effects=[dict(commodity=c, country="*", factor=f) for c, f in n1.items()]),
        dict(headline="BREAKING: Panama Canal drought restricts transits",
             body="Water levels force daily transit caps. Bulk and heavy goods face higher freight, pushing up "
                  "costs of steel, cement, coal, oil, textiles and autos.",
             effects=[dict(commodity=c, country="*", factor=f) for c, f in n2.items()]),
        dict(headline="FLASH: Supply chains realign as trade routes reshuffle",
             body="Re-routed trade and new supplier contracts change who produces what cheaply. Check your own "
                  "unit prices before locking production.",
             effects=[dict(commodity=c, country=k, factor=adj2[k][c]) for k in countries for c in comms
                      if abs(adj2[k][c] - 1.0) > 1e-9]),
    ]
    for i, n in enumerate(news, 1):
        n["id"] = i; n["round"] = 2; n["published"] = False; n["ts_published"] = None

    # ---- targets
    targets = {}
    for r in "123":
        targets[r] = {c: int(X["targets"][r][c]) for c in X["comms"]}
        for e in EXTRA_COMMS:
            targets[r][e[0]] = e[4]

    # ---- who can produce what (per round). Default: each country makes PER_COUNTRY commodities, chosen by
    # lowest price index (price / world average) with a balanced number of producers per commodity.
    eff2 = {}
    for k in countries:
        eff2[k] = {}
        for c in comms:
            f = 1.0
            for n in news:
                for e in n["effects"]:
                    if e["commodity"] == c and e["country"] in ("*", k):
                        f *= e["factor"]
            eff2[k][c] = prices["1"][k][c] * f
    grids = {"1": prices["1"], "2": eff2, "3": prices["3"]}
    can_make = {r: auto_assign(grids[r], countries, comms, avg, 3, rng) for r in ("1", "2", "3")}

    commodities = [dict(name=comms[i], sector=sectors[i], pollution=poll[i]) for i in range(len(comms))]
    codes = make_codes(len(countries), rng)
    C = [dict(name=countries[i], code=codes[i], team="", budget=int(X["start_budget"])) for i in range(len(countries))]

    rs = X["rs"]
    rounds = {
        "1": dict(title="Round 1 · Open pit", mode="normal", enabled=True, pollution_active=False,
                  pollution_limit=rs["1"]["limit"], penalty_per_unit=rs["1"]["penalty"], bonus_on=True, topup=0, news_round=False),
        "2": dict(title="Round 2 · News flash", mode="news", enabled=True, pollution_active=False,
                  pollution_limit=rs["2"]["limit"], penalty_per_unit=rs["2"]["penalty"], bonus_on=True, topup=200000, news_round=True),
        "3": dict(title="Round 3 · Sustainability", mode="sustainability", enabled=True, pollution_active=True,
                  pollution_limit=rs["3"]["limit"], penalty_per_unit=rs["3"]["penalty"], bonus_on=False, topup=0, news_round=False),
        "4": dict(title="Round 4 · Auction (not built yet)", mode="auction", enabled=False, pollution_active=True,
                  pollution_limit=rs["4"]["limit"], penalty_per_unit=rs["4"]["penalty"], bonus_on=False, topup=0, news_round=False),
    }
    config = dict(
        base_costs={k: dict(v) for k, v in prices["1"].items()}, can_make=can_make, commodities=commodities, countries=C, prices=prices, targets=targets, rounds=rounds,
        bonus_tiers=[list(t) for t in X["tiers"]],
        loan_rate=0.10, loan_cap=None, require_validation=False, max_open_offers=5, auto_advance=False,
        production_minutes=10, trading_minutes=15,
        weights={"achievement": 0.40, "budget": 0.30, "trade": 0.15, "adapt": 0.15},
        show_rankings=False, coordinator_password="pit-admin", title="MERCATUS · Pit Trading Simulator",
    )
    return dict(config=config, news=news)
