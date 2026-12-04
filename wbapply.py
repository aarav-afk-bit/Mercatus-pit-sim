"""Loads the Mercatus.xlsx figures (R1/R2/R3 price grids for teams 1-20, targets, pollution) into a game state S
(the dict held in game_state.json). Used for new games (seed.build_default) and as a one-off migration."""
import json, os, copy
HERE = os.path.dirname(os.path.abspath(__file__))
BONUS_BASE = 1500000
W = json.load(open(os.path.join(HERE, "seed_workbook.json")))


def apply(S):
    cfg, g = S["config"], S["game"]
    names = W["names"]
    old_sector = {c["name"]: c.get("sector", "") for c in cfg["commodities"]}
    cfg["commodities"] = [dict(name=n, sector=old_sector.get(n, ""), pollution=W["POL"][i]) for i, n in enumerate(names)]
    C = [c["name"] for c in cfg["countries"]]
    for rr, key in (("1", "R1"), ("2", "R2"), ("3", "R3")):
        old = cfg["prices"][rr]
        new = {}
        for i, k in enumerate(C):
            if i < 20:
                new[k] = {n: int(W[key][i][j]) for j, n in enumerate(names)}
            else:   # countries 21+ are not in the workbook: keep their placeholder prices
                new[k] = {n: int(old[k].get(n, 1000)) for n in names}
        cfg["prices"][rr] = new
        cm = cfg.setdefault("can_make", {}).setdefault(rr, {})
        for k in C:             # every country may produce every commodity (the price grid sets what it costs)
            cm[k] = list(names)
        cfg["targets"][rr] = {n: int(W["T" + rr][j]) for j, n in enumerate(names)}
    cfg["base_costs"] = copy.deepcopy(cfg["prices"]["1"])
    for grid in cfg.get("country_targets", {}).values():
        for k in grid:
            for n in list(grid[k]):
                if n not in names: grid[k].pop(n)
    for r in g["plans"]:
        for p in g["plans"][r].values():
            for n in list(p["qty"]):
                if n not in names: p["qty"].pop(n)
    # the R2 grid is already the post-news price: seeded news items become text-only so they do not double-apply
    for n in g["news"]:
        if not n.get("published"):
            n["effects"] = []
        else:
            n["effects"] = [e for e in n["effects"] if e["commodity"] in names]
    cfg["prices_locked"] = True
    rewards(S)
    ensure_round4(S)
    return S


def rewards(S):
    """200,000 top-up at the start of every round after round 1. Bonus after every round: share of BONUS_BASE by target achievement
    (handwritten table). Scoring: targets 65%, budget 20%, trade 15%, adaptability removed."""
    cfg = S["config"]
    for r in ("2", "3", "4"):
        cfg["rounds"][r]["topup"] = 200000
    for r in ("1", "2", "3", "4"):
        cfg["rounds"][r]["bonus_on"] = True
    cfg["bonus_base"] = BONUS_BASE
    cfg["bonus_pcts"] = [[0.0, 0.0]] + [[0.40 + 0.05 * i, 0.35 + 0.05 * i] for i in range(10)] + [[0.90, 0.85]]
    cfg["bonus_pcts"] = [[round(a, 2), round(b, 2)] for a, b in cfg["bonus_pcts"]]
    cfg["bonus_pcts"] = [t for t in cfg["bonus_pcts"] if not (t[0] == 0.90 and t[1] == 0.80)]   # 85-90 -> 80, 90-100 -> 85
    cfg["bonus_pcts"].sort()
    cfg["bonus_tiers"] = [[a, int(round(b * BONUS_BASE))] for a, b in cfg["bonus_pcts"]]
    cfg["weights"] = {"achievement": 0.65, "budget": 0.20, "trade": 0.15, "adapt": 0.0}
    return S


def ensure_round4(S):
    """Round 4 = patent auction, then production and trading. Starts as a copy of Round 3 (coordinators change the prices themselves)."""
    cfg, g = S["config"], S["game"]
    names = [c["name"] for c in cfg["commodities"]]
    if "4" not in cfg["prices"]:
        cfg["prices"]["4"] = copy.deepcopy(cfg["prices"]["3"])
    if "4" not in cfg["targets"]:
        cfg["targets"]["4"] = dict(cfg["targets"]["3"])
    cm = cfg.setdefault("can_make", {})
    if "4" not in cm:
        cm["4"] = {k: list(names) for k in cfg["prices"]["4"]}
    rc = cfg["rounds"]["4"]
    if not rc.get("enabled") and rc.get("mode") == "auction" and not rc.get("_r4"):
        rc.update(title="Round 4 · Patent auction", enabled=True, topup=200000, bonus_on=True, pollution_active=True, news_round=False, _r4=True)
    g.setdefault("rounds", {}).setdefault("4", dict(phase="locked", phase_end=None, phase_started=None))
    g.setdefault("plans", {}).setdefault("4", {})
    g.setdefault("auction", dict(patents=[dict(id=i, name=f"Patent {i}", desc="", min_bid=0, status="open", winner=None, price=0, adj_id=None) for i in range(1, 5)], bids={}))
    return S
