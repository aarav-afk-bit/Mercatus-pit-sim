"""Coordinator edit operations: rename / add / delete countries and commodities, bulk config edits,
Excel import / export."""
import io, base64, copy
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment
from engine import GameError, ROUNDS


def _rename_key(d, old, new):
    if old in d:
        d[new] = d.pop(old)


def rename_country(G, old, new):
    new = (new or "").strip()
    with G.lock:
        if not new:
            raise GameError("Name cannot be empty")
        if new != old and new in G.country_names():
            raise GameError("A country with that name exists")
        c = G.country(old)
        c["name"] = new
        for grid in _grids(G):
            _rename_key(grid, old, new)
        for r in ROUNDS:
            _rename_key(G.g["plans"][r], old, new)
        for grid in G.cfg.get("can_make", {}).values():
            _rename_key(grid, old, new)
        for grid in G.cfg.get("country_targets", {}).values():
            _rename_key(grid, old, new)
        for t in G.g["trades"]:
            if t["a"] == old: t["a"] = new
            if t["b"] == old: t["b"] = new
        for o in G.g["offers"]:
            if o["poster"] == old: o["poster"] = new
            if o["taker"] == old: o["taker"] = new
        for p in G.g["proposals"]:
            if p["frm"] == old: p["frm"] = new
            if p["to"] == old: p["to"] = new
        for n in G.g["news"]:
            for e in n["effects"]:
                if e["country"] == old: e["country"] = new
        for a in G.g["adjust"]:
            if a["country"] == old: a["country"] = new
        _rename_key(G.g["adaptability"], old, new)
        for s in G.sessions.values():
            if s.get("country") == old: s["country"] = new
        G.bump()


def rename_commodity(G, old, new):
    new = (new or "").strip()
    with G.lock:
        if not new:
            raise GameError("Name cannot be empty")
        if new != old and new in G.comm_names():
            raise GameError("A commodity with that name exists")
        G.comm(old)["name"] = new
        for grid in _grids(G):
            for k in grid:
                _rename_key(grid[k], old, new)
        for r in G.cfg["targets"]:
            _rename_key(G.cfg["targets"][r], old, new)
        for grid in G.cfg.get("can_make", {}).values():
            for k in grid:
                grid[k] = [new if x == old else x for x in grid[k]]
        for grid in G.cfg.get("country_targets", {}).values():
            for k in grid:
                _rename_key(grid[k], old, new)
        for r in ROUNDS:
            for p in G.g["plans"][r].values():
                _rename_key(p["qty"], old, new)
        for t in G.g["trades"]:
            if t["a_give"] == old: t["a_give"] = new
            if t["b_give"] == old: t["b_give"] = new
        for o in G.g["offers"]:
            if o["give"] == old: o["give"] = new
            if o["want"] == old: o["want"] = new
        for p in G.g["proposals"]:
            if p["give"] == old: p["give"] = new
            if p["want"] == old: p["want"] = new
        for n in G.g["news"]:
            for e in n["effects"]:
                if e["commodity"] == old: e["commodity"] = new
        G.bump()


def add_country(G, name, budget=1_000_000):
    name = (name or "").strip()
    with G.lock:
        if not name:
            raise GameError("Name cannot be empty")
        if name in G.country_names():
            raise GameError("A country with that name exists")
        import seed, random
        code = seed.make_codes(1, random.Random())[0]
        while code in [c["code"] for c in G.cfg["countries"]]:
            code = seed.make_codes(1, random.Random())[0]
        G.cfg["countries"].append(dict(name=name, code=code, team="", budget=int(budget)))
        W = G.weights()
        for grid in _grids(G):
            grid[name] = {c: int(round(W[c])) for c in G.comm_names()}
        for r, grid in G.cfg.setdefault("can_make", {}).items():
            fewest = sorted(G.comm_names(), key=lambda c: sum(1 for v in grid.values() if c in v))[:3]
            grid[name] = sorted(fewest, key=G.comm_names().index)
        G.bump()


def delete_country(G, name):
    with G.lock:
        G.country(name)
        if any(t["status"] == "executed" and name in (t["a"], t["b"]) for t in G.g["trades"]):
            raise GameError("This country has executed trades - void them first")
        G.cfg["countries"] = [c for c in G.cfg["countries"] if c["name"] != name]
        for grid in _grids(G):
            grid.pop(name, None)
        for r in ROUNDS:
            G.g["plans"][r].pop(name, None)
        for grid in G.cfg.get("can_make", {}).values():
            grid.pop(name, None)
        for grid in G.cfg.get("country_targets", {}).values():
            grid.pop(name, None)
        G.g["trades"] = [t for t in G.g["trades"] if name not in (t["a"], t["b"])]
        G.g["offers"] = [o for o in G.g["offers"] if name not in (o["poster"], o["taker"])]
        G.g["proposals"] = [p for p in G.g["proposals"] if name not in (p["frm"], p["to"])]
        for n in G.g["news"]:
            n["effects"] = [e for e in n["effects"] if e["country"] != name]
        G.g["adjust"] = [a for a in G.g["adjust"] if a["country"] != name]
        G.g["adaptability"].pop(name, None)
        for tok in [t for t, s in G.sessions.items() if s.get("country") == name]:
            G.sessions.pop(tok)
        G.bump()


def add_commodity(G, name, sector="", pollution=0, price=1000, target=50):
    name = (name or "").strip()
    with G.lock:
        if not name:
            raise GameError("Name cannot be empty")
        if name in G.comm_names():
            raise GameError("A commodity with that name exists")
        G.cfg["commodities"].append(dict(name=name, sector=sector or "General", pollution=int(pollution)))
        for grid in _grids(G):
            for k in grid:
                grid[k][name] = int(price)
        for r in G.cfg["targets"]:
            G.cfg["targets"][r][name] = int(target)
        G.bump()


def delete_commodity(G, name):
    with G.lock:
        G.comm(name)
        if any(t["status"] == "executed" and name in (t["a_give"], t["b_give"]) for t in G.g["trades"]):
            raise GameError("Executed trades use this commodity - void them first")
        G.cfg["commodities"] = [c for c in G.cfg["commodities"] if c["name"] != name]
        for grid in _grids(G):
            for k in grid:
                grid[k].pop(name, None)
        for r in G.cfg["targets"]:
            G.cfg["targets"][r].pop(name, None)
        for grid in G.cfg.get("can_make", {}).values():
            for k in grid:
                grid[k] = [x for x in grid[k] if x != name]
        for grid in G.cfg.get("country_targets", {}).values():
            for k in grid:
                grid[k].pop(name, None)
        for r in ROUNDS:
            for p in G.g["plans"][r].values():
                p["qty"].pop(name, None)
        G.g["trades"] = [t for t in G.g["trades"] if name not in (t["a_give"], t["b_give"])]
        G.g["offers"] = [o for o in G.g["offers"] if name not in (o["give"], o["want"])]
        G.g["proposals"] = [p for p in G.g["proposals"] if name not in (p["give"], p["want"])]
        for n in G.g["news"]:
            n["effects"] = [e for e in n["effects"] if e["commodity"] != name]
        G.bump()


# ------------------------------------------------------------------ bulk edits
def _num(v, name, kind=float, lo=None, hi=None):
    try:
        x = kind(v)
    except Exception:
        raise GameError(f"{name}: not a valid number")
    if lo is not None and x < lo or hi is not None and x > hi:
        raise GameError(f"{name}: out of range")
    return x


def set_settings(G, d):
    cfg = G.cfg
    with G.lock:
        if "loan_rate" in d: cfg["loan_rate"] = _num(d["loan_rate"], "loan rate", float, 0, 5)
        if "loan_cap" in d:
            cfg["loan_cap"] = None if d["loan_cap"] in (None, "", 0, "0") else int(_num(d["loan_cap"], "loan cap", float, 0))
        for k in ("require_validation", "auto_advance", "show_rankings", "participant_trading"):
            if k in d: cfg[k] = bool(d[k])
        if "max_open_offers" in d: cfg["max_open_offers"] = int(_num(d["max_open_offers"], "max offers", float, 1, 50))
        for k in ("production_minutes", "trading_minutes"):
            if k in d: cfg[k] = _num(d[k], k, float, 0, 600)
        if "title" in d and str(d["title"]).strip(): cfg["title"] = str(d["title"]).strip()
        if "coordinator_password" in d and str(d["coordinator_password"]).strip():
            cfg["coordinator_password"] = str(d["coordinator_password"]).strip()
        if "weights" in d:
            w = {k: _num(d["weights"].get(k, 0), k, float, 0, 1) for k in ("achievement", "budget", "trade", "adapt")}
            cfg["weights"] = w
        if "bonus_tiers" in d:
            tiers = [[_num(a, "tier threshold", float, 0, 1), int(_num(b, "tier bonus", float, 0))] for a, b in d["bonus_tiers"]]
            if not tiers:
                raise GameError("Need at least one bonus tier")
            cfg["bonus_tiers"] = sorted(tiers)
            base = cfg.get("bonus_base") or 1
            cfg["bonus_pcts"] = [[t, round(a / base, 4)] for t, a in cfg["bonus_tiers"]]
        if "bonus_base" in d:
            base = int(_num(d["bonus_base"], "bonus base", float, 1))
            cfg["bonus_base"] = base
            cfg["bonus_tiers"] = [[t, int(round(p * base))] for t, p in cfg.get("bonus_pcts", [])] or cfg["bonus_tiers"]
        G.bump()


def set_round_cfg(G, r, d):
    with G.lock:
        rc = G.rcfg(r)
        if "title" in d: rc["title"] = str(d["title"])[:80]
        for k in ("pollution_active", "bonus_on", "news_round"):
            if k in d: rc[k] = bool(d[k])
        if "pollution_limit" in d: rc["pollution_limit"] = int(_num(d["pollution_limit"], "limit", float, 0))
        if "penalty_per_unit" in d: rc["penalty_per_unit"] = int(_num(d["penalty_per_unit"], "penalty", float, 0))
        if "topup" in d: rc["topup"] = int(_num(d["topup"], "top-up", float))
        G.bump()


def set_countries(G, rows):
    """rows: [{name, budget, team, code}] - edits existing countries (by current name)"""
    with G.lock:
        codes = {}
        for row in rows:
            c = G.country(row["name"])
            if "budget" in row: c["budget"] = int(_num(row["budget"], "budget", float, 0))
            if "team" in row: c["team"] = str(row["team"])[:60]
            if "code" in row:
                code = str(row["code"]).strip().upper()
                if len(code) < 3: raise GameError("Join codes need at least 3 characters")
                c["code"] = code
        allc = [c["code"] for c in G.cfg["countries"]]
        if len(set(allc)) != len(allc):
            raise GameError("Join codes must be unique")
        G.bump()


def set_commodities(G, rows):
    with G.lock:
        for row in rows:
            c = G.comm(row["name"])
            if "sector" in row: c["sector"] = str(row["sector"])[:40]
            if "pollution" in row: c["pollution"] = _num(row["pollution"], "pollution", float, 0)
        G.bump()


def set_can_make(G, r, country, commodity, on):
    """tick / untick one cell of the 'who can produce what' grid"""
    with G.lock:
        G.country(country); G.comm(commodity)
        grid = G.cfg.setdefault("can_make", {}).setdefault(str(r), {})
        lst = grid.setdefault(country, [])
        if on and commodity not in lst:
            lst.append(commodity)
            lst.sort(key=G.comm_names().index)
        if not on and commodity in lst:
            if int(G.plan(r, country)["qty"].get(commodity, 0) or 0) > 0:
                raise GameError(f"{country} has already planned production of {commodity} in round {r} - set that quantity to 0 first")
            lst.remove(commodity)
        G.bump()


def set_can_make_row(G, r, country, commodities):
    with G.lock:
        G.country(country)
        names = G.comm_names()
        new = [c for c in names if c in set(commodities)]
        old = G.cfg.setdefault("can_make", {}).setdefault(str(r), {}).get(country, [])
        for c in old:
            if c not in new and int(G.plan(r, country)["qty"].get(c, 0) or 0) > 0:
                raise GameError(f"{country} has already planned production of {c} in round {r}")
        G.cfg["can_make"][str(r)][country] = new
        G.bump()


def auto_assign_round(G, r, per_country, seed_val=None):
    import seed, random
    with G.lock:
        if G.phase(r) not in ("locked",):
            raise GameError("Auto-assign only works before the round is released")
        per = int(_num(per_country, "commodities per country", float, 1, len(G.comm_names())))
        rng = random.Random(seed_val)
        grid = {k: {c: G.price(r, k, c) for c in G.comm_names()} for k in G.country_names()}
        W = G.weights()
        out = seed.auto_assign(grid, G.country_names(), G.comm_names(), W, per, rng)
        G.cfg.setdefault("can_make", {})[str(r)] = out
        G.log(f"Round {r}: producers auto-assigned ({per} commodities per country)")
        G.bump()


def copy_can_make(G, src, dst):
    with G.lock:
        if G.phase(dst) != "locked":
            raise GameError("Target round has already started")
        G.cfg.setdefault("can_make", {})[str(dst)] = {k: list(v) for k, v in G.cfg["can_make"][str(src)].items()}
        G.bump()


def _grids(G):
    """every country x commodity money grid: the three round price grids plus the base unit costs"""
    g = list(G.cfg["prices"].values())
    if G.cfg.get("base_costs"):
        g.append(G.cfg["base_costs"])
    return g


def _unlocked(G):
    if G.cfg.get("prices_locked", True):
        raise GameError("Prices are locked - press 'Unlock prices to edit' on the Prices tab first")


def set_prices_locked(G, locked):
    with G.lock:
        G.cfg["prices_locked"] = bool(locked)
        G.log("Prices " + ("locked" if locked else "UNLOCKED for editing"))
        G.bump()


def set_base_costs(G, grid):
    """base unit costs (only used to weight target achievement, like the workbook's section 3 world average)"""
    with G.lock:
        _unlocked(G)
        cur = G.cfg.setdefault("base_costs", copy.deepcopy(G.cfg["prices"]["1"]))
        for k, row in grid.items():
            if k not in cur: continue
            for c, v in row.items():
                if c in cur[k]:
                    cur[k][c] = int(_num(v, f"{k}/{c}", float, 0, 10_000_000))
        G.bump()


def set_prices(G, r, grid):
    """grid: {country: {commodity: price}} (partial ok)"""
    with G.lock:
        _unlocked(G)
        cur = G.cfg["prices"][str(r)]
        for k, row in grid.items():
            if k not in cur: continue
            for c, v in row.items():
                if c in cur[k]:
                    cur[k][c] = int(_num(v, f"{k}/{c}", float, 0, 10_000_000))
        G.bump()


def set_country_target(G, r, country, commodity, value):
    """per-country target override. value None / '' removes the override (back to the round default)."""
    with G.lock:
        G.country(country); G.comm(commodity)
        ct = G.cfg.setdefault("country_targets", {}).setdefault(str(r), {})
        row = ct.setdefault(country, {})
        if value is None or value == "":
            row.pop(commodity, None)
        else:
            row[commodity] = int(_num(value, "target", float, 0, 1_000_000))
        if not row:
            ct.pop(country, None)
        G.bump()


def reset_country_targets(G, r, country=None):
    with G.lock:
        ct = G.cfg.setdefault("country_targets", {}).setdefault(str(r), {})
        if country is None:
            ct.clear()
        else:
            ct.pop(country, None)
        G.bump()


def set_targets(G, r, d):
    with G.lock:
        cur = G.cfg["targets"].setdefault(str(r), {})
        for c, v in d.items():
            if c in G.comm_names():
                cur[c] = int(_num(v, f"target {c}", float, 0, 1_000_000))
        G.bump()


def save_news(G, d):
    with G.lock:
        effects = []
        for e in d.get("effects", []):
            if e["commodity"] not in G.comm_names(): continue
            if e["country"] != "*" and e["country"] not in G.country_names(): continue
            f = _num(e["factor"], "factor", float, 0.01, 20)
            effects.append(dict(commodity=e["commodity"], country=e["country"], factor=f))
        nid = d.get("id")
        if nid:
            n = next((x for x in G.g["news"] if x["id"] == nid), None)
            if not n: raise GameError("News not found")
            if n["published"]: raise GameError("Withdraw the news before editing it")
        else:
            n = dict(id=G.next_id("news"), published=False, ts_published=None)
            G.g["news"].append(n)
        n.update(round=int(d.get("round", 2)), headline=str(d.get("headline", "")).strip()[:200] or "News flash",
                 body=str(d.get("body", "")).strip()[:1000], effects=effects)
        G.bump()
        return n


def delete_news(G, nid):
    with G.lock:
        n = next((x for x in G.g["news"] if x["id"] == nid), None)
        if not n: raise GameError("News not found")
        if n["published"]: raise GameError("Withdraw it first")
        G.g["news"].remove(n); G.bump()


def add_adjustment(G, country, r, amount, note):
    with G.lock:
        G.country(country)
        a = dict(id=G.next_id("adj"), country=country, round=int(r), amount=int(_num(amount, "amount", float)), note=str(note)[:100])
        G.g["adjust"].append(a)
        G.log(f"Budget adjustment {a['amount']:+,} for {country} (R{r}): {a['note']}")
        G.bump()


def delete_adjustment(G, aid):
    with G.lock:
        G.g["adjust"] = [a for a in G.g["adjust"] if a["id"] != aid]; G.bump()


def regen_codes(G):
    import seed, random
    with G.lock:
        codes = seed.make_codes(len(G.cfg["countries"]), random.Random())
        for c, code in zip(G.cfg["countries"], codes):
            c["code"] = code
        G.sessions = {t: s for t, s in G.sessions.items() if s.get("role") == "c"}
        G.bump()


def reset_game(G, full=False):
    with G.lock:
        keep = None if full else G.cfg
        fresh = G._fresh(keep_config=keep)
        G.S = fresh
        G.sessions = {t: s for t, s in G.sessions.items() if s.get("role") == "c"}
        G.save()


# --------------------------------------------------------------------- excel
HEAD = PatternFill("solid", fgColor="1F3A5F")
INPUT = PatternFill("solid", fgColor="FFF6CC")


def export_setup(G):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    comms = G.comm_names(); countries = G.country_names()
    for r in ("1", "2", "3"):
        ws = wb.create_sheet(f"Prices R{r}")
        ws.append(["Country"] + comms)
        for k in countries:
            ws.append([k] + [G.cfg["prices"][r][k][c] for c in comms])
        _style(ws, len(comms) + 1)
    for r in ("1", "2", "3"):
        ws = wb.create_sheet(f"Producers R{r}")
        ws.append(["Country"] + comms)
        for k in countries:
            ws.append([k] + ["Y" if G.can_make(r, k, c) else "" for c in comms])
        _style(ws, len(comms) + 1)
    ws = wb.create_sheet("Targets")
    ws.append(["Commodity", "Sector", "Pollution/unit", "Round 1", "Round 2", "Round 3"])
    for c in G.cfg["commodities"]:
        ws.append([c["name"], c["sector"], c["pollution"]] + [G.cfg["targets"].get(r, {}).get(c["name"], 0) for r in ("1", "2", "3")])
    _style(ws, 6)
    ws = wb.create_sheet("Countries")
    ws.append(["Country", "Budget", "Team", "Join code"])
    for c in G.cfg["countries"]:
        ws.append([c["name"], c["budget"], c["team"], c["code"]])
    _style(ws, 4)
    bio = io.BytesIO(); wb.save(bio); return bio.getvalue()


def _style(ws, ncols):
    for i in range(1, ncols + 1):
        c = ws.cell(1, i); c.font = Font(bold=True, color="FFFFFF"); c.fill = HEAD
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = 16
    ws.freeze_panes = "B2"
    for row in ws.iter_rows(min_row=2, min_col=2):
        for c in row:
            c.fill = INPUT


def import_setup(G, b64):
    try:
        wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(b64)), data_only=True)
    except Exception:
        raise GameError("Could not read that file - upload an .xlsx")
    notes = []
    with G.lock:
        _unlocked(G)
        for r in ("1", "2", "3"):
            nm = f"Prices R{r}"
            if nm not in wb.sheetnames: continue
            ws = wb[nm]
            hdr = [c.value for c in ws[1]]
            grid, bad = {}, 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                k = row[0]
                if k not in G.country_names():
                    if k: notes.append(f"{nm}: unknown country '{k}' skipped")
                    continue
                grid[k] = {}
                for h, v in zip(hdr[1:], row[1:]):
                    if h in G.comm_names() and v not in (None, ""):
                        grid[k][h] = v
            set_prices(G, r, grid); notes.append(f"{nm}: {len(grid)} countries updated")
        for r in ("1", "2", "3"):
            nm = f"Producers R{r}"
            if nm not in wb.sheetnames: continue
            ws = wb[nm]; hdr = [c.value for c in ws[1]]; n = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                k = row[0]
                if k not in G.country_names(): continue
                lst = [h for h, v in zip(hdr[1:], row[1:]) if h in G.comm_names() and str(v or "").strip().upper() in ("Y", "1", "YES", "X", "TRUE")]
                set_can_make_row(G, r, k, lst); n += 1
            notes.append(f"{nm}: {n} countries updated")
        if "Targets" in wb.sheetnames:
            ws = wb["Targets"]; n = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row[0] not in G.comm_names(): continue
                c = G.comm(row[0])
                if row[1]: c["sector"] = str(row[1])
                if row[2] is not None: c["pollution"] = _num(row[2], "pollution", float, 0)
                for i, r in enumerate(("1", "2", "3")):
                    if len(row) > 3 + i and row[3 + i] is not None:
                        G.cfg["targets"].setdefault(r, {})[row[0]] = int(_num(row[3 + i], "target", float, 0))
                n += 1
            notes.append(f"Targets: {n} commodities updated")
        if "Countries" in wb.sheetnames:
            ws = wb["Countries"]; n = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                if row[0] not in G.country_names(): continue
                c = G.country(row[0])
                if row[1] is not None: c["budget"] = int(_num(row[1], "budget", float, 0))
                if row[2] is not None: c["team"] = str(row[2])
                n += 1
            notes.append(f"Countries: {n} updated (join codes are not imported)")
        G.bump()
    return notes


def export_results(G):
    wb = openpyxl.Workbook(); wb.remove(wb.active)
    ws = wb.create_sheet("Summary")
    ws.append(["Round", "Country", "Team", "Opening", "Adjust", "Loan repaid (principal)", "Loan interest paid", "Production cost",
               "Pollution penalty", "Closing", "Loan taken", "Achievement", "Own-production achievement", "Bonus", "Carried forward"])
    for c in G.cfg["countries"]:
        tl = G.timeline(c["name"])
        for r, t in tl.items():
            if not t["started"]: continue
            ws.append([r, c["name"], c["team"], t["opening"], t["adjust"], t["repay_principal"], t["repay_interest"], t["production"],
                       t["penalty"], t["closing"], t["loan"], round(t["achievement"], 4), round(t["own_achievement"], 4), t["bonus"], t["carried"]])
    _style(ws, 15)
    ws = wb.create_sheet("Trades")
    ws.append(["ID", "Round", "Country A", "A gives", "Qty", "Country B", "B gives", "Qty", "Status", "Source", "Note"])
    for t in G.g["trades"]:
        ws.append([t["id"], t["round"], t["a"], t["a_give"], t["a_qty"], t["b"], t["b_give"], t["b_qty"], t["status"], t["source"], t.get("note", "")])
    _style(ws, 11)
    ws = wb.create_sheet("Scoreboard")
    ws.append(["Rank", "Country", "Achievement", "Budget mgmt", "Trade effectiveness", "Round 1 score", "Round 2 score", "Round 3 score", "Round 4 score", "FINAL (25% per round)", "Final budget", "Loan outstanding"])
    for s in G.scoreboard():
        ws.append([s["rank"], s["country"], round(s["achievement"], 4), round(s["budget"], 4), round(s["trade"], 4)] + [(round(s["rounds"].get(str(r)) or 0, 4)) for r in (1, 2, 3, 4)] + [round(s["total"], 4), s["budget_final"], s["loan"]])
    _style(ws, 12)
    bio = io.BytesIO(); wb.save(bio); return bio.getvalue()
