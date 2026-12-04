"""Game engine: state, rules and calculations. No web code here."""
import json, os, time, math, threading, copy
import seed

ROUNDS = ["1", "2", "3", "4"]
PHASES = ["locked", "auction", "news", "production", "trading", "closed"]


class GameError(Exception):
    pass


def now():
    return time.time()


def xl_round(x):
    """Round like Excel's ROUND(x,0): halves go up (Python's round() would go to the even number)."""
    return int(math.floor(round(x, 6) + 0.5))


class Game:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.sessions = {}  # token -> {"role":"p"/"c","country":..}
        if os.path.exists(path):
            try:
                self.S = json.load(open(path))
                self._migrate()
            except Exception:
                self.S = self._fresh()
        else:
            self.S = self._fresh()
        self.save()

    # ------------------------------------------------------------------ state
    def _fresh(self, keep_config=None):
        d = seed.build_default()
        cfg = keep_config if keep_config is not None else d["config"]
        S = dict(
            version=1, config=cfg,
            game=dict(
                current_round=0,
                rounds={r: dict(phase="locked", phase_end=None, phase_started=None) for r in ROUNDS},
                plans={r: {} for r in ROUNDS},
                trades=[], offers=[], proposals=[], news=copy.deepcopy(d["news"]),
                adjust=[],       # manual budget adjustments {id,country,round,amount,note}
                adaptability={}, counters=dict(trade=0, offer=0, prop=0, news=100, adj=0),
                log=[],
            ),
        )
        import wbapply
        if keep_config is None:
            wbapply.apply(S)
        wbapply.ensure_round4(S)
        return S

    def _migrate(self):
        S = self.S
        S.setdefault("version", 1)
        g = S["game"]
        g.setdefault("adjust", []); g.setdefault("adaptability", {}); g.setdefault("log", [])
        g.setdefault("counters", dict(trade=0, offer=0, prop=0, news=100, adj=0))
        cfg = S["config"]
        cfg.setdefault("prices_locked", True)
        import wbapply
        wbapply.ensure_round4(S)
        if "base_costs" not in cfg:                      # base unit cost grid (Excel section 3), starts equal to Round 1 prices
            cfg["base_costs"] = copy.deepcopy(cfg["prices"]["1"])
        # three Round 3 cells were 1 credit off the workbook (rounding); fix only if still at the old value
        for (rr, k, c, old, new) in (("3", "Cindara", "Animal livestock", 1336, 1337), ("3", "Dravia", "Gold", 1852, 1853), ("3", "Eldoria", "Gold", 4132, 4133)):
            try:
                if cfg["prices"][rr][k][c] == old:
                    cfg["prices"][rr][k][c] = new
            except KeyError:
                pass

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            json.dump(self.S, open(tmp, "w"))
            os.replace(tmp, self.path)

    def bump(self):
        self.S["version"] += 1
        self.save()

    def log(self, msg):
        g = self.S["game"]
        g["log"].append(dict(ts=now(), msg=msg))
        del g["log"][:-500]

    @property
    def cfg(self):
        return self.S["config"]

    @property
    def g(self):
        return self.S["game"]

    def next_id(self, key):
        self.g["counters"][key] += 1
        return self.g["counters"][key]

    # ---------------------------------------------------------------- lookups
    def country(self, name):
        for c in self.cfg["countries"]:
            if c["name"] == name:
                return c
        raise GameError("Unknown country")

    def country_names(self):
        return [c["name"] for c in self.cfg["countries"]]

    def comm_names(self):
        return [c["name"] for c in self.cfg["commodities"]]

    def comm(self, name):
        for c in self.cfg["commodities"]:
            if c["name"] == name:
                return c
        raise GameError("Unknown commodity")

    def rcfg(self, r):
        return self.cfg["rounds"][str(r)]

    def phase(self, r):
        return self.g["rounds"][str(r)]["phase"]

    def plan(self, r, country):
        p = self.g["plans"][str(r)].setdefault(country, dict(qty={}, locked=False))
        return p

    def can_make(self, r, country, comm=None):
        cm = self.cfg.get("can_make")
        if cm is None:
            return True if comm else self.comm_names()
        lst = cm.get(str(r), {}).get(country, [])
        return (comm in lst) if comm else list(lst)

    def producers(self, r, comm):
        cm = self.cfg.get("can_make", {}).get(str(r), {})
        return [k for k, v in cm.items() if comm in v]

    def targets(self, r, country=None):
        """production targets for a round; a country can have its own override per commodity"""
        base = self.cfg["targets"].get(str(r), {})
        if country is None:
            return base
        ov = self.cfg.get("country_targets", {}).get(str(r), {}).get(country)
        if not ov:
            return base
        out = dict(base)
        out.update(ov)
        return out

    def weights(self):
        """value weight per commodity = world average of the base unit costs (the Excel's section 3 "World average cost")"""
        p = self.cfg.get("base_costs") or self.cfg["prices"]["1"]
        out = {}
        for c in self.comm_names():
            vals = [p[k][c] for k in p if c in p[k]]
            out[c] = (sum(vals) / len(vals)) if vals else 1.0
        return out

    # ----------------------------------------------------------------- prices
    def start_price(self, r, country, comm):
        return self.cfg["prices"][str(r)].get(country, {}).get(comm, 0)

    def news_factor(self, r, country, comm):
        f = 1.0
        for n in self.g["news"]:
            if n["round"] == int(r) and n["published"]:
                for e in n["effects"]:
                    if e["commodity"] == comm and e["country"] in ("*", country):
                        f *= float(e["factor"])
        return f

    def price(self, r, country, comm):
        return xl_round(self.start_price(r, country, comm) * self.news_factor(r, country, comm)) + self.carbon_cost(r, comm)

    def carbon_cost(self, r, comm):
        """no more fines: when sustainability is on, every unit costs more in proportion to its pollution per unit"""
        rc = self.rcfg(r)
        if not rc["pollution_active"]:
            return 0
        pm = next((c["pollution"] for c in self.cfg["commodities"] if c["name"] == comm), 0)
        return int(round(pm * rc["penalty_per_unit"]))

    # --------------------------------------------------------------- holdings
    def holdings(self, r, country):
        """executed trades only"""
        r = int(r)
        qty = self.plan(r, country)["qty"]
        H = {c: dict(prod=int(qty.get(c, 0) or 0), recv=0, given=0, reserved=0) for c in self.comm_names()}
        for t in self.g["trades"]:
            if t["round"] != r or t["status"] not in ("executed", "pending"):
                continue
            ex = t["status"] == "executed"
            if t["a"] == country:
                if ex:
                    H[t["a_give"]]["given"] += t["a_qty"]; H[t["b_give"]]["recv"] += t["b_qty"]
                else:
                    H[t["a_give"]]["reserved"] += t["a_qty"]
            if t["b"] == country:
                if ex:
                    H[t["b_give"]]["given"] += t["b_qty"]; H[t["a_give"]]["recv"] += t["a_qty"]
                else:
                    H[t["b_give"]]["reserved"] += t["b_qty"]
        for c, h in H.items():
            h["final"] = h["prod"] + h["recv"] - h["given"]
            h["free"] = h["final"] - h["reserved"]
        return H

    # ----------------------------------------------------------- round maths
    def pollution(self, r, country):
        qty = self.plan(r, country)["qty"]
        pm = {c["name"]: c["pollution"] for c in self.cfg["commodities"]}
        return sum(int(qty.get(c, 0) or 0) * pm[c] for c in pm)

    def penalty(self, r, country):
        return 0   # pollution fines were replaced by a higher unit cost (see carbon_cost)

    def production_cost(self, r, country):
        qty = self.plan(r, country)["qty"]
        return sum(int(qty.get(c, 0) or 0) * self.price(r, country, c) for c in self.comm_names())

    def achievement(self, r, country):
        W = self.weights(); T = self.targets(r, country); H = self.holdings(r, country)
        tot = sum(T.get(c, 0) * W[c] for c in W)
        got = sum(min(max(H[c]["final"], 0), T.get(c, 0)) * W[c] for c in W)
        own = sum(min(H[c]["prod"], T.get(c, 0)) * W[c] for c in W)
        return (got / tot if tot else 0.0), (own / tot if tot else 0.0), tot, got, own

    def bonus_for(self, ach):
        b = 0
        for th, amt in sorted(self.cfg["bonus_tiers"], key=lambda x: x[0]):
            if round(ach, 6) >= th:
                b = amt
        return b

    def timeline(self, country):
        """Budget walk through all rounds. Returns {round: dict}."""
        out = {}
        carried = None
        prev_loan = 0
        rate = self.cfg["loan_rate"]
        base_budget = self.country(country)["budget"]
        for r in (1, 2, 3, 4):
            rc = self.rcfg(r)
            ph = self.phase(r)
            if not rc["enabled"]:
                break
            opening = (base_budget if r == 1 else carried) + (rc["topup"] if r > 1 else 0)
            adj = sum(a["amount"] for a in self.g["adjust"] if a["country"] == country and a["round"] == r)
            repay_principal = prev_loan
            repay_interest = round(prev_loan * rate)
            repay = repay_principal + repay_interest
            available = opening + adj - repay
            prod = self.production_cost(r, country)
            pen = self.penalty(r, country)
            spend = prod + pen
            left = available - spend
            loan_new = max(0, -left)
            closing = max(0, left)
            ach, own_ach, tot, got, own = self.achievement(r, country)
            bonus = self.bonus_for(ach) if rc["bonus_on"] else 0
            final = ph == "closed"
            started = ph != "locked"
            out[r] = dict(round=r, opening=opening, adjust=adj, repay_principal=repay_principal,
                          repay_interest=repay_interest, repay=repay, available=available,
                          production=prod, penalty=pen, spend=spend, left=left, loan=loan_new,
                          loan_interest=round(loan_new * rate), loan_repay_next=loan_new + round(loan_new * rate),
                          closing=closing, bonus=bonus, bonus_final=final, achievement=ach, own_achievement=own_ach,
                          target_value=tot, counted_value=got, own_value=own, carried=closing + (bonus if final else 0),
                          started=started, closed=final)
            carried = closing + (bonus if final else 0)
            prev_loan = loan_new
        return out

    def trade_effectiveness(self, r, country):
        ach, own_ach, tot, got, own = self.achievement(r, country)
        shortfall = tot - own
        if shortfall <= 1e-9:
            return 1.0
        return max(0.0, min(1.0, (got - own) / shortfall))

    # ------------------------------------------------------------ validation
    def _int(self, v, name="quantity", minimum=0, maximum=10_000_000):
        try:
            if isinstance(v, float) and not v.is_integer():
                raise ValueError
            i = int(v)
        except Exception:
            raise GameError(f"{name} must be a whole number")
        if i < minimum or i > maximum:
            raise GameError(f"{name} must be between {minimum} and {maximum}")
        return i

    # ------------------------------------------------------------ production
    def set_qty(self, country, r, qty, by_coord=False):
        r = int(r)
        with self.lock:
            if self.phase(r) != "production" and not by_coord:
                raise GameError("Production is not open for this round")
            p = self.plan(r, country)
            if p["locked"] and not by_coord:
                raise GameError("Production is locked - unlock it to edit")
            names = set(self.comm_names())
            new = dict(p["qty"])
            for c, v in qty.items():
                if c not in names:
                    continue
                q = self._int(v, f"{c} quantity", 0, 1_000_000)
                if q > 0 and not self.can_make(r, country, c):
                    raise GameError(f"{country} cannot produce {c} - get it through trade")
                new[c] = q
            if by_coord and self.phase(r) in ("trading", "closed"):
                # changing production after trading started could break trade holdings
                H_old = self.holdings(r, country)
                old = p["qty"]; p["qty"] = new
                H = self.holdings(r, country)
                if any(h["final"] < 0 or h["free"] < 0 for h in H.values()):
                    p["qty"] = old
                    raise GameError("That change would leave the country holding less than it already traded away")
            else:
                p["qty"] = new
            self.bump()

    def lock_plan(self, country, r, lock=True, by_coord=False):
        r = int(r)
        with self.lock:
            if self.phase(r) != "production":
                raise GameError("Production is not open for this round")
            p = self.plan(r, country)
            if lock:
                cap = self.cfg["loan_cap"]
                t = self.timeline(country)[r]
                if cap is not None and t["loan"] > cap and not by_coord:
                    raise GameError(f"Loan needed ({t['loan']:,}) is above the loan limit ({cap:,}). Reduce production.")
            p["locked"] = bool(lock)
            self.log(f"{country} {'locked' if lock else 'unlocked'} production R{r}")
            self.bump()

    # --------------------------------------------------------------- phases
    def release_round(self, r):
        r = int(r)
        with self.lock:
            if not self.rcfg(r)["enabled"]:
                raise GameError("This round is not enabled (not built yet)")
            if self.phase(r) != "locked":
                raise GameError("Round already released")
            if r > 1 and self.phase(r - 1) != "closed":
                raise GameError(f"Close round {r-1} first")
            self.g["current_round"] = r
            if self.rcfg(r)["mode"] == "auction":              # sealed-bid patent auction first
                self.g["rounds"][str(r)].update(phase="auction", phase_started=now(), phase_end=None)
                self.log(f"Round {r} released - patent auction (sealed bids)")
            elif any(n["round"] == r for n in self.g["news"]):     # news first (if there is any), then production
                self.g["rounds"][str(r)].update(phase="news", phase_started=now(), phase_end=None)
                self.log(f"Round {r} released - news phase (publish the news, then start production)")
            else:
                self.g["rounds"][str(r)].update(phase="production", phase_started=now())
                self._set_timer(r, "production")
                self.log(f"Round {r} released - production open")
            self.bump()

    def start_production(self, r):
        r = int(r)
        with self.lock:
            if self.phase(r) not in ("news", "auction"):
                raise GameError("Round is not in the news or auction phase")
            self.g["rounds"][str(r)].update(phase="production", phase_started=now())
            self._set_timer(r, "production")
            self.log(f"Round {r}: production opened")
            self.bump()

    def _set_timer(self, r, phase):
        mins = self.cfg["production_minutes"] if phase == "production" else self.cfg["trading_minutes"]
        self.g["rounds"][str(r)]["phase_end"] = (now() + mins * 60) if mins else None

    def set_timer(self, r, minutes):
        with self.lock:
            rd = self.g["rounds"][str(int(r))]
            rd["phase_end"] = (now() + float(minutes) * 60) if minutes else None
            self.bump()

    def open_trading(self, r):
        r = int(r)
        with self.lock:
            if self.phase(r) != "production":
                raise GameError("Round is not in the production phase")
            for c in self.country_names():
                self.plan(r, c)["locked"] = True
            self.g["rounds"][str(r)].update(phase="trading", phase_started=now())
            self._set_timer(r, "trading")
            self.log(f"Round {r}: trading (pit) opened, production locked for everyone")
            self.bump()

    def reopen_production(self, r):
        r = int(r)
        with self.lock:
            if self.phase(r) != "trading":
                raise GameError("Only possible while trading is open")
            if any(t["round"] == r and t["status"] in ("executed", "pending") for t in self.g["trades"]):
                raise GameError("Trades already exist this round - void them first")
            for o in self.g["offers"]:
                if o["round"] == r and o["status"] == "open":
                    o["status"] = "cancelled"
            for p in self.g["proposals"]:
                if p["round"] == r and p["status"] == "pending":
                    p["status"] = "cancelled"
            self.g["rounds"][str(r)].update(phase="production", phase_started=now())
            self._set_timer(r, "production")
            self.log(f"Round {r}: back to production")
            self.bump()

    def close_round(self, r):
        r = int(r)
        with self.lock:
            if self.phase(r) != "trading":
                raise GameError("Round is not in the trading phase")
            for t in self.g["trades"]:
                if t["round"] == r and t["status"] == "pending":
                    t["status"] = "voided"; t["note"] = "not validated before close"
            for o in self.g["offers"]:
                if o["round"] == r and o["status"] == "open":
                    o["status"] = "cancelled"
            for p in self.g["proposals"]:
                if p["round"] == r and p["status"] == "pending":
                    p["status"] = "cancelled"
            self.g["rounds"][str(r)].update(phase="closed", phase_end=None)
            self.log(f"Round {r} closed - results final")
            self.bump()

    def reopen_trading(self, r):
        r = int(r)
        with self.lock:
            if self.phase(r) != "closed":
                raise GameError("Round is not closed")
            if r < 4 and self.phase(r + 1) != "locked":
                raise GameError("The next round has already started")
            self.g["rounds"][str(r)].update(phase="trading", phase_started=now())
            self._set_timer(r, "trading")
            self.log(f"Round {r} re-opened for trading")
            self.bump()

    def reset_round(self, r):
        """wipe a round completely (plans, trades, news publication) - only the latest started round"""
        r = int(r)
        with self.lock:
            if r < 4 and self.phase(r + 1) != "locked":
                raise GameError("Reset the later rounds first")
            self.g["plans"][str(r)] = {}
            if self.rcfg(r)["mode"] == "auction":
                for pt in self.g["auction"]["patents"]:
                    pt.update(status="open", winner=None, price=0, adj_id=None)
                self.g["auction"]["bids"] = {}; self.g["auction"]["bid_ts"] = {}
                self.g["adjust"] = [a for a in self.g["adjust"] if not (a["round"] == r and a["note"].startswith("Patent:"))]
            self.g["trades"] = [t for t in self.g["trades"] if t["round"] != r]
            self.g["offers"] = [t for t in self.g["offers"] if t["round"] != r]
            self.g["proposals"] = [t for t in self.g["proposals"] if t["round"] != r]
            for n in self.g["news"]:
                if n["round"] == r:
                    n["published"] = False; n["ts_published"] = None
            self.g["rounds"][str(r)].update(phase="locked", phase_end=None, phase_started=None)
            self.g["current_round"] = max([int(x) for x in ROUNDS if self.phase(x) != "locked"] or [0])
            self.log(f"Round {r} reset")
            self.bump()

    # --------------------------------------------------------------- patent auction
    def auction_round(self):
        return next((int(r) for r in ROUNDS if self.cfg["rounds"][r]["mode"] == "auction" and self.cfg["rounds"][r]["enabled"]), None)

    def _patent(self, pid):
        pt = next((x for x in self.g["auction"]["patents"] if x["id"] == int(pid)), None)
        if not pt:
            raise GameError("Patent not found")
        return pt

    def place_bid(self, country, pid, amount):
        with self.lock:
            r = self.auction_round()
            if r is None or self.phase(r) != "auction":
                raise GameError("The auction is not open")
            pt = self._patent(pid)
            if pt["status"] != "open":
                raise GameError("That patent has already been allotted")
            bids = self.g["auction"]["bids"].setdefault(str(pt["id"]), {})
            tss = self.g["auction"].setdefault("bid_ts", {}).setdefault(str(pt["id"]), {})
            if not amount:
                bids.pop(country, None); tss.pop(country, None); self.bump(); return
            amount = self._int(amount, "bid", 1, 1_000_000_000)
            if amount < int(pt.get("min_bid") or 0):
                raise GameError(f"The minimum bid is {int(pt['min_bid']):,}")
            avail = self.timeline(country)[r]["available"]
            if amount > avail:
                raise GameError(f"Your bid is above your available budget ({avail:,})")
            if bids.get(country) != amount:        # earliest bid wins a tie: only a changed amount gets a new timestamp
                tss[country] = now()
            bids[country] = amount
            self.bump()

    def set_patents(self, rows):
        with self.lock:
            for d in rows:
                pt = self._patent(d["id"])
                pt["name"] = str(d.get("name", pt["name"]))[:60]
                pt["desc"] = str(d.get("desc", pt["desc"]))[:400]
                pt["min_bid"] = max(0, int(d.get("min_bid") or 0))
            self.bump()

    def allot_patent(self, pid, country, price):
        with self.lock:
            r = self.auction_round()
            pt = self._patent(pid); self.country(country)
            if pt["status"] != "open":
                raise GameError("Already allotted - un-allot it first")
            price = self._int(price, "price", 0, 1_000_000_000)
            a = dict(id=self.next_id("adj"), country=country, round=r, amount=-price, note=f"Patent: {pt['name']}")
            self.g["adjust"].append(a)
            pt.update(status="allotted", winner=country, price=price, adj_id=a["id"])
            self.log(f"{pt['name']} allotted to {country} for {price:,} (deducted from budget)")
            self.bump()

    def unallot_patent(self, pid):
        with self.lock:
            pt = self._patent(pid)
            self.g["adjust"] = [a for a in self.g["adjust"] if a["id"] != pt.get("adj_id")]
            pt.update(status="open", winner=None, price=0, adj_id=None)
            self.log(f"{pt['name']} un-allotted (money returned)")
            self.bump()

    def clear_bid(self, pid, country):
        with self.lock:
            self.g["auction"]["bids"].get(str(int(pid)), {}).pop(country, None)
            self.g["auction"].get("bid_ts", {}).get(str(int(pid)), {}).pop(country, None); self.bump()

    def tick(self):
        """called every second: auto advance when timers expire (if enabled)"""
        if not self.cfg["auto_advance"]:
            return
        with self.lock:
            for r in (1, 2, 3, 4):
                rd = self.g["rounds"][str(r)]
                if rd["phase_end"] and now() >= rd["phase_end"]:
                    try:
                        if rd["phase"] == "production":
                            self.open_trading(r)
                        elif rd["phase"] == "trading":
                            self.close_round(r)
                    except GameError:
                        pass

    # ------------------------------------------------------------------ news
    def publish_news(self, nid):
        with self.lock:
            n = next((x for x in self.g["news"] if x["id"] == nid), None)
            if not n:
                raise GameError("News item not found")
            r = n["round"]
            if n["published"]:
                raise GameError("Already published")
            if self.phase(r) not in ("news", "production"):
                raise GameError(f"News can only be published in the news or production phase of Round {r}")
            n["published"] = True; n["ts_published"] = now()
            if self.phase(r) == "production":
                for c in self.country_names():       # re-open production so everyone re-checks prices
                    self.plan(r, c)["locked"] = False
            self.log(f"NEWS published: {n['headline']}")
            self.bump()

    def unpublish_news(self, nid):
        with self.lock:
            n = next((x for x in self.g["news"] if x["id"] == nid), None)
            if not n:
                raise GameError("News item not found")
            if self.phase(n["round"]) not in ("news", "production", "locked"):
                raise GameError("Cannot withdraw news after trading has started")
            n["published"] = False; n["ts_published"] = None
            self.bump()

    # ---------------------------------------------------------------- trading
    def _check_pair(self, r, a, a_give, a_qty, b, b_give, b_qty, ignore_trade=None):
        if self.phase(r) != "trading":
            raise GameError("The pit is not open (trading phase only)")
        if a == b:
            raise GameError("Cannot trade with yourself")
        if a_give == b_give:
            raise GameError("The two commodities must be different")
        for c in (a_give, b_give):
            self.comm(c)
        if a_qty <= 0 or b_qty <= 0:
            raise GameError("Quantities must be positive")
        ha = self.holdings(r, a)[a_give]["free"]
        hb = self.holdings(r, b)[b_give]["free"]
        if ha < a_qty:
            raise GameError(f"{a} does not hold enough {a_give} (free: {ha})")
        if hb < b_qty:
            raise GameError(f"{b} does not hold enough {b_give} (free: {hb})")

    def _make_trade(self, r, a, a_give, a_qty, b, b_give, b_qty, source, force_execute=False):
        self._check_pair(r, a, a_give, a_qty, b, b_give, b_qty)
        need_val = self.cfg["require_validation"] and not force_execute
        t = dict(id=self.next_id("trade"), round=int(r), a=a, a_give=a_give, a_qty=a_qty,
                 b=b, b_give=b_give, b_qty=b_qty, status="pending" if need_val else "executed",
                 source=source, ts=now(), note="")
        self.g["trades"].append(t)
        self.log(f"Trade #{t['id']} R{r}: {a} gives {a_qty} {a_give} <-> {b} gives {b_qty} {b_give} [{t['status']}]")
        return t

    def post_offer(self, country, r, give, give_qty, want, want_qty):
        r = int(r)
        with self.lock:
            if self.phase(r) != "trading":
                raise GameError("The pit is not open")
            give_qty = self._int(give_qty, "give quantity", 1); want_qty = self._int(want_qty, "want quantity", 1)
            self.comm(give); self.comm(want)
            if give == want:
                raise GameError("Pick two different commodities")
            if self.holdings(r, country)[give]["free"] < give_qty:
                raise GameError(f"You do not hold {give_qty} {give} to give")
            open_n = sum(1 for o in self.g["offers"] if o["round"] == r and o["poster"] == country and o["status"] == "open")
            if open_n >= self.cfg["max_open_offers"]:
                raise GameError(f"You already have {open_n} open offers - cancel one first")
            o = dict(id=self.next_id("offer"), round=r, poster=country, give=give, give_qty=give_qty,
                     want=want, want_qty=want_qty, status="open", taker=None, trade_id=None, ts=now())
            self.g["offers"].append(o)
            self.bump()
            return o

    def take_offer(self, country, oid):
        with self.lock:
            o = next((x for x in self.g["offers"] if x["id"] == oid), None)
            if not o or o["status"] != "open":
                raise GameError("That offer is no longer available")
            if o["poster"] == country:
                raise GameError("That is your own offer")
            t = self._make_trade(o["round"], o["poster"], o["give"], o["give_qty"], country, o["want"], o["want_qty"], "pit offer")
            o["status"] = "taken"; o["taker"] = country; o["trade_id"] = t["id"]
            self.bump()
            return t

    def cancel_offer(self, country, oid, by_coord=False):
        with self.lock:
            o = next((x for x in self.g["offers"] if x["id"] == oid), None)
            if not o or o["status"] != "open":
                raise GameError("Offer not open")
            if o["poster"] != country and not by_coord:
                raise GameError("Not your offer")
            o["status"] = "cancelled"; self.bump()

    def propose(self, country, r, to, give, give_qty, want, want_qty):
        r = int(r)
        with self.lock:
            if self.phase(r) != "trading":
                raise GameError("The pit is not open")
            if to == country:
                raise GameError("Pick another country")
            self.country(to)
            give_qty = self._int(give_qty, "give quantity", 1); want_qty = self._int(want_qty, "want quantity", 1)
            self.comm(give); self.comm(want)
            if give == want:
                raise GameError("Pick two different commodities")
            if self.holdings(r, country)[give]["free"] < give_qty:
                raise GameError(f"You do not hold {give_qty} {give} to give")
            open_n = sum(1 for p in self.g["proposals"] if p["round"] == r and p["frm"] == country and p["status"] == "pending")
            if open_n >= 8:
                raise GameError("Too many open proposals - wait for replies or cancel some")
            p = dict(id=self.next_id("prop"), round=r, frm=country, to=to, give=give, give_qty=give_qty,
                     want=want, want_qty=want_qty, status="pending", trade_id=None, ts=now())
            self.g["proposals"].append(p)
            self.bump()
            return p

    def answer_proposal(self, country, pid, action):
        with self.lock:
            p = next((x for x in self.g["proposals"] if x["id"] == pid), None)
            if not p or p["status"] != "pending":
                raise GameError("Proposal no longer pending")
            if action == "cancel":
                if p["frm"] != country:
                    raise GameError("Not your proposal")
                p["status"] = "cancelled"
            elif action == "decline":
                if p["to"] != country:
                    raise GameError("Not addressed to you")
                p["status"] = "declined"
            elif action == "accept":
                if p["to"] != country:
                    raise GameError("Not addressed to you")
                t = self._make_trade(p["round"], p["frm"], p["give"], p["give_qty"], country, p["want"], p["want_qty"], "proposal")
                p["status"] = "accepted"; p["trade_id"] = t["id"]
            else:
                raise GameError("Bad action")
            self.bump()

    def manual_trade(self, r, a, a_give, a_qty, b, b_give, b_qty):
        with self.lock:
            a_qty = self._int(a_qty, "A quantity", 1); b_qty = self._int(b_qty, "B quantity", 1)
            self.country(a); self.country(b)
            t = self._make_trade(int(r), a, a_give, a_qty, b, b_give, b_qty, "coordinator", force_execute=True)
            self.bump(); return t

    def validate_trade(self, tid):
        with self.lock:
            t = next((x for x in self.g["trades"] if x["id"] == tid), None)
            if not t or t["status"] != "pending":
                raise GameError("Trade is not pending")
            t["status"] = "executed"   # reserved stock is already part of 'free' check
            H = self.holdings(t["round"], t["a"]); H2 = self.holdings(t["round"], t["b"])
            if H[t["a_give"]]["final"] < 0 or H2[t["b_give"]]["final"] < 0:
                t["status"] = "pending"
                raise GameError("A country no longer holds enough stock to validate this trade")
            self.log(f"Trade #{tid} validated"); self.bump()

    def void_trade(self, tid, note=""):
        with self.lock:
            t = next((x for x in self.g["trades"] if x["id"] == tid), None)
            if not t or t["status"] == "voided":
                raise GameError("Trade not found or already void")
            prev = t["status"]
            t["status"] = "voided"; t["note"] = note or "voided by coordinator"
            # voiding an executed trade must not leave anyone negative
            for c in (t["a"], t["b"]):
                if any(h["final"] < 0 for h in self.holdings(t["round"], c).values()):
                    t["status"] = prev; t["note"] = ""
                    raise GameError(f"Voiding would leave {c} short of stock for later trades - void those first")
            self.log(f"Trade #{tid} voided"); self.bump()

    # ----------------------------------------------------------------- scoring
    def balance(self):
        """The workbook's balance checks. A: cost for each country to make ALL targets itself at the prices now in force.
        B: world cost if every commodity is made by its cheapest producer, against the total of all starting budgets."""
        names = self.country_names(); comms = self.comm_names()
        A = {}; B = {}
        total_budget = sum(c["budget"] for c in self.cfg["countries"])
        for r in (1, 2, 3, 4):
            if not self.rcfg(r)["enabled"]:
                continue
            row = {}
            for n in names:
                T = self.targets(r, n)
                row[n] = sum(T.get(c, 0) * self.price(r, n, c) for c in comms)
            A[str(r)] = row
            base = self.targets(r)
            world = 0
            for c in comms:
                prod = self.producers(r, c) or names
                world += base.get(c, 0) * min(self.price(r, n, c) for n in prod)
            world *= len(names)
            B[str(r)] = dict(cost=world, budget=total_budget, headroom=total_budget - world)
        return dict(A=A, B=B)

    def scoreboard(self):
        """Each round is graded on its own (targets / budget / trade) and counts for 1/N of the final score (25% each for 4 rounds)."""
        W = self.cfg["weights"]
        names = self.country_names()
        rounds = [r for r in (1, 2, 3, 4) if self.rcfg(r)["enabled"]]
        share = 1.0 / max(1, len(rounds))
        closed = [r for r in rounds if self.phase(r) == "closed"]
        tls = {c: self.timeline(c) for c in names}
        per = {c: {} for c in names}
        for r in closed:
            net = {c: tls[c][r]["carried"] - tls[c][r]["loan"] for c in names}
            best = max(net.values() or [0])
            for c in names:
                ach = tls[c][r]["achievement"]; te = self.trade_effectiveness(r, c)
                bud = (max(0.0, net[c]) / best) if best > 0 else 0.0
                per[c][r] = dict(achievement=ach, budget=bud, trade=te,
                                 total=W["achievement"] * ach + W["budget"] * bud + W["trade"] * te)
        rows = []
        for c in names:
            P = per[c]; n = len(closed)
            last = tls[c][closed[-1]] if closed else None
            rows.append(dict(
                country=c,
                achievement=(sum(P[r]["achievement"] for r in closed) / n) if n else 0.0,
                budget=(sum(P[r]["budget"] for r in closed) / n) if n else 0.0,
                trade=(sum(P[r]["trade"] for r in closed) / n) if n else 0.0,
                adapt=0.0, adapt_raw=None,
                rounds={str(r): (P[r]["total"] if r in P else None) for r in rounds},
                total=sum(share * P[r]["total"] for r in closed),
                budget_final=(last["carried"] if last else None),
                net_final=((last["carried"] - last["loan"]) if last else None),
                loan=(last["loan"] if last else 0),
                interest=sum(tls[c][r]["repay_interest"] for r in closed), penalties=0))
        rows.sort(key=lambda x: -x["total"])
        for i, rw in enumerate(rows, 1):
            rw["rank"] = i
        return rows
