import json
import os, secrets, time, asyncio, socket
from fastapi import FastAPI, Request, HTTPException, Header, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

import engine, admin_ops
from engine import Game, GameError, now

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("PIT_DATA", os.path.join(HERE, "game_state.json"))
G = Game(DATA)
if os.environ.get("PIT_COORD_PASSWORD"):      # cloud hosting: the coordinator password comes from the host's settings, never from the code
    G.cfg["coordinator_password"] = os.environ["PIT_COORD_PASSWORD"].strip()
app = FastAPI(title="Pit Trading Simulator")
LAST_SEEN = {}   # country -> ts


@app.on_event("startup")
async def _bg():
    async def loop():
        while True:
            await asyncio.sleep(1)
            try:
                G.tick()
            except Exception:
                pass
    asyncio.create_task(loop())


@app.exception_handler(GameError)
async def game_error(_, exc):
    return JSONResponse({"error": str(exc)}, status_code=400)


# ------------------------------------------------------------------- auth
PUBLIC_URL = {"url": None}
COORD_URL = {"url": None}   # separate tunnel for the coordinator (password protected)
FAILS = {}                  # ip -> [timestamps of wrong passwords]
DEFAULT_PW = "pit-admin"


def _host(request: Request):
    return (request.headers.get("host") or "").split(":")[0].lower()


def is_remote(request: Request):
    return bool(request.headers.get("cf-connecting-ip") or request.headers.get("x-forwarded-for") or request.headers.get("cf-ray"))


def local_only(request: Request):
    """Coordinator pages open on the laptop itself, or through the separate coordinator link only."""
    if os.environ.get("PIT_ALLOW_REMOTE_COORD") == "1":
        return
    if is_remote(request):
        cu = COORD_URL["url"]
        if cu and _host(request) == cu.replace("https://", "").lower():
            return
        raise HTTPException(403, "The coordinator screen does not open on this link")
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "The coordinator screen only opens on the host laptop")


def need_trading():
    if not G.cfg.get("participant_trading", False):
        raise GameError("Deals are recorded by the coordinator in this game - tell them your deal")


def need_p(token):
    s = G.sessions.get(token or "")
    if not s or s["role"] != "p":
        raise HTTPException(401, "Please log in again")
    LAST_SEEN[s["country"]] = now()
    return s["country"]


def need_c(request, token):
    local_only(request)
    s = G.sessions.get(token or "")
    if not s or s["role"] != "c":
        raise HTTPException(401, "Coordinator login required")


# ------------------------------------------------------------------ pages
@app.get("/")
def home(request: Request):
    cu = COORD_URL["url"]
    if cu and is_remote(request) and _host(request) == cu.replace("https://", "").lower():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/coordinator")   # the coordinator link opens the coordinator screen
    return FileResponse(os.path.join(HERE, "static", "participant.html"))


@app.get("/coordinator")
def coord_page(request: Request):
    local_only(request)
    return FileResponse(os.path.join(HERE, "static", "coordinator.html"))


@app.get("/favicon.ico")
def fav():
    return Response(status_code=204)


app.mount("/static", StaticFiles(directory=os.path.join(HERE, "static")), name="static")


@app.get("/api/countries")
def public_countries():
    return dict(title=G.cfg["title"], countries=G.country_names())


@app.post("/api/login")
async def login(request: Request):
    d = await request.json()
    c = next((x for x in G.cfg["countries"] if x["name"] == d.get("country")), None)
    if not c or str(d.get("code", "")).strip().upper() != c["code"].upper():
        raise HTTPException(401, "Wrong country or join code")
    tok = secrets.token_urlsafe(16)
    G.sessions[tok] = dict(role="p", country=c["name"])
    LAST_SEEN[c["name"]] = now()
    with G.lock:
        j = G.g.setdefault("joined", {}).setdefault(c["name"], dict(first=now(), last_login=None, logins=0))
        j["last_login"] = now(); j["logins"] += 1
        G.save()
    return dict(token=tok, country=c["name"])


@app.post("/api/c/login")
async def clogin(request: Request):
    local_only(request)
    d = await request.json()
    ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
    recent = [t for t in FAILS.get(ip, []) if now() - t < 300]
    if len(recent) >= 5:
        raise HTTPException(429, "Too many wrong passwords - wait a few minutes")
    if is_remote(request) and G.cfg["coordinator_password"] == DEFAULT_PW:
        raise HTTPException(403, "Change the coordinator password (Setup tab on the laptop) before using the coordinator link")
    if d.get("password") != G.cfg["coordinator_password"]:
        FAILS[ip] = recent + [now()]
        raise HTTPException(401, "Wrong password")
    tok = secrets.token_urlsafe(16)
    G.sessions[tok] = dict(role="c")
    return dict(token=tok)


# --------------------------------------------------------- participant view
def shown_round(sel=None):
    if sel:
        return int(sel)
    cr = G.g["current_round"]
    return cr if cr else 1


def round_info():
    out = []
    for r in (1, 2, 3, 4):
        rc = G.rcfg(r); rd = G.g["rounds"][str(r)]
        out.append(dict(round=r, title=rc["title"], mode=rc["mode"], enabled=rc["enabled"], phase=rd["phase"],
                        phase_end=rd["phase_end"], pollution_active=rc["pollution_active"], news_round=rc["news_round"]))
    return out


def sel_view(country, r):
    """everything one country may see about round r (never other countries' data)"""
    rc = G.rcfg(r); phase = G.phase(r)
    v = dict(round=r, phase=phase, title=rc["title"], mode=rc["mode"], pollution_active=rc["pollution_active"],
             pollution_limit=rc["pollution_limit"], penalty_per_unit=rc["penalty_per_unit"], news_round=rc["news_round"],
             bonus_on=rc["bonus_on"], rows=[], budget=None, locked=False, offers=[], my_offers=[], prop_in=[], prop_out=[],
             trades=[], news=[], pollution_total=0)
    if phase == "locked":
        return v
    T = G.targets(r, country); H = G.holdings(r, country); W = G.weights()
    plan = G.plan(r, country)
    for c in G.cfg["commodities"]:
        n = c["name"]; h = H[n]
        price = G.price(r, country, n); start = G.start_price(r, country, n)
        prev = G.price(r - 1, country, n) if r > 1 and G.rcfg(r - 1)["enabled"] else None
        tgt = T.get(n, 0)
        can = G.can_make(r, country, n)
        final = h["final"]
        status = "-"
        if tgt > 0:
            status = "met" if final >= tgt else "short"
        if final < 0:
            status = "negative"
        v["rows"].append(dict(commodity=n, sector=c["sector"], can_make=can, price=price if can else None, start_price=start if can else None, prev_price=prev if can else None,
                              target=tgt, qty=plan["qty"].get(n, 0), pollution=(c["pollution"] if (rc["pollution_active"] and can) else None),
                              prod=h["prod"], recv=h["recv"], given=h["given"], reserved=h["reserved"], final=final, free=h["free"],
                              met_pct=(min(max(final, 0), tgt) / tgt if tgt else 1.0), status=status))
    tl = G.timeline(country)
    v["budget"] = tl[r]
    v["locked"] = plan["locked"]
    v["pollution_total"] = G.pollution(r, country) if rc["pollution_active"] else 0
    v["trade_effectiveness"] = G.trade_effectiveness(r, country)
    # news (published only) with this country's own price effect
    for n in G.g["news"]:
        if n["round"] == r and n["published"]:
            mine = []
            for c in G.comm_names():
                if not G.can_make(r, country, c):
                    continue
                f = 1.0
                for e in n["effects"]:
                    if e["commodity"] == c and e["country"] in ("*", country):
                        f *= e["factor"]
                if abs(f - 1) > 1e-9:
                    mine.append(dict(commodity=c, pct=round((f - 1) * 100, 1)))
            v["news"].append(dict(id=n["id"], headline=n["headline"], body=n["body"], ts=n["ts_published"], mine=mine))
    if G.rcfg(r)["mode"] == "auction":
        A_ = G.g["auction"]
        v["auction"] = dict(open=(phase == "auction"), patents=[dict(id=pt["id"], name=pt["name"], desc=pt["desc"], min_bid=pt.get("min_bid", 0), status=pt["status"],
                            winner=pt["winner"], mine=(pt["winner"] == country), my_bid=A_["bids"].get(str(pt["id"]), {}).get(country)) for pt in A_["patents"]])
    # pit
    for o in G.g["offers"]:
        if o["round"] != r:
            continue
        if o["status"] == "open":
            item = dict(id=o["id"], give=o["give"], give_qty=o["give_qty"], want=o["want"], want_qty=o["want_qty"], ts=o["ts"], mine=o["poster"] == country)
            (v["my_offers"] if item["mine"] else v["offers"]).append(item)
    for p in G.g["proposals"]:
        if p["round"] != r:
            continue
        if p["to"] == country:
            v["prop_in"].append(dict(p))
        elif p["frm"] == country:
            v["prop_out"].append(dict(p))
    v["prop_in"].sort(key=lambda x: -x["id"]); v["prop_out"].sort(key=lambda x: -x["id"])
    for t in G.g["trades"]:
        if t["round"] == r and country in (t["a"], t["b"]):
            me_a = t["a"] == country
            v["trades"].append(dict(id=t["id"], status=t["status"], partner=t["b"] if me_a else t["a"],
                                    i_give=t["a_give"] if me_a else t["b_give"], i_give_qty=t["a_qty"] if me_a else t["b_qty"],
                                    i_get=t["b_give"] if me_a else t["a_give"], i_get_qty=t["b_qty"] if me_a else t["a_qty"],
                                    source=t["source"], ts=t["ts"], note=t.get("note", "")))
    v["trades"].sort(key=lambda x: -x["id"])
    return v


def participant_view(country, r):
    c = G.country(country)
    d = dict(version=G.S["version"], server_time=now(), title=G.cfg["title"], country=country, team=c["team"],
             rounds=round_info(), current_round=G.g["current_round"], loan_rate=G.cfg["loan_rate"],
             loan_cap=G.cfg["loan_cap"], validation=G.cfg["require_validation"], participant_trading=bool(G.cfg.get("participant_trading", False)),
             countries=[x for x in G.country_names() if x != country], commodities=G.comm_names(),
             sel=sel_view(country, r))
    if G.cfg["show_rankings"]:
        closed = [x for x in (1, 2, 3, 4) if G.rcfg(x)["enabled"] and G.phase(x) == "closed"]
        if closed:
            sb = G.scoreboard()
            d["rankings"] = [dict(rank=s["rank"], country=s["country"], total=s["total"]) for s in sb]
    return d


@app.get("/api/p/state")
def p_state(x_token: str = Header(None), round: int = None, v: int = -1):
    country = need_p(x_token)
    r = shown_round(round)
    if r not in (1, 2, 3, 4):
        raise HTTPException(400, "bad round")
    return participant_view(country, r)


@app.post("/api/p/qty")
async def p_qty(request: Request, x_token: str = Header(None)):
    c = need_p(x_token); d = await request.json()
    G.set_qty(c, d["round"], d["qty"])
    return dict(ok=True)


@app.post("/api/p/bid")
async def p_bid(request: Request, x_token: str = Header(None)):
    c = need_p(x_token); d = await request.json()
    G.place_bid(c, d["patent"], d.get("amount")); return dict(ok=True)


@app.post("/api/p/lock")
async def p_lock(request: Request, x_token: str = Header(None)):
    c = need_p(x_token); d = await request.json()
    if "qty" in d:
        G.set_qty(c, d["round"], d["qty"])
    G.lock_plan(c, d["round"], bool(d.get("lock", True)))
    return dict(ok=True)


@app.post("/api/p/offer")
async def p_offer(request: Request, x_token: str = Header(None)):
    c = need_p(x_token); need_trading(); d = await request.json()
    G.post_offer(c, d["round"], d["give"], d["give_qty"], d["want"], d["want_qty"]); return dict(ok=True)


@app.post("/api/p/offer/{oid}/{action}")
def p_offer_act(oid: int, action: str, x_token: str = Header(None)):
    c = need_p(x_token); need_trading()
    if action == "take":
        t = G.take_offer(c, oid)
        return dict(ok=True, pending=t["status"] == "pending")
    if action == "cancel":
        G.cancel_offer(c, oid); return dict(ok=True)
    raise HTTPException(400, "bad action")


@app.post("/api/p/propose")
async def p_prop(request: Request, x_token: str = Header(None)):
    c = need_p(x_token); need_trading(); d = await request.json()
    G.propose(c, d["round"], d["to"], d["give"], d["give_qty"], d["want"], d["want_qty"]); return dict(ok=True)


@app.post("/api/p/proposal/{pid}/{action}")
def p_prop_act(pid: int, action: str, x_token: str = Header(None)):
    c = need_p(x_token); need_trading()
    G.answer_proposal(c, pid, action); return dict(ok=True)


# ---------------------------------------------------------- coordinator view
def country_row(c, r):
    n = c["name"]; tl = G.timeline(n)
    t = tl.get(r)
    H = G.holdings(r, n); T = G.targets(r, n)
    short = sum(1 for k in T if T[k] > 0 and H[k]["final"] < T[k])
    p = G.plan(r, n)
    return dict(name=n, team=c["team"], budget=c["budget"], code=c["code"], t=t, locked=p["locked"],
                qty=p["qty"], pollution=G.pollution(r, n), short=short, targets=T,
                online=(now() - LAST_SEEN.get(n, 0)) < 8, last_seen=LAST_SEEN.get(n),
                te=G.trade_effectiveness(r, n), hold={k: H[k] for k in H},
                prices={k: G.price(r, n, k) for k in G.comm_names()}, can=G.can_make(r, n),
                loan_over_cap=bool(G.cfg["loan_cap"] is not None and t and t["loan"] > G.cfg["loan_cap"]))


def coordinator_view(r):
    cur = G.g["current_round"]
    rows = [country_row(c, r) for c in G.cfg["countries"]]
    return dict(version=G.S["version"], server_time=now(), config=G.cfg, rounds=round_info(),
                current_round=cur, round=r, rows=rows, weights=G.weights(), targets=G.targets(r),
                offers=G.g["offers"], proposals=G.g["proposals"], trades=G.g["trades"], news=G.g["news"],
                adjust=G.g["adjust"], auction=G.g["auction"], log=G.g["log"][-120:], adaptability=G.g["adaptability"],
                scoreboard=G.scoreboard(), balance=G.balance(), eff_prices={n: {k: G.price(r, n, k) for k in G.comm_names()} for n in G.country_names()})


def joined_info():
    return G.g.get("joined", {})


@app.get("/api/c/state")
def c_state(request: Request, x_token: str = Header(None), round: int = None, v: int = -1, rv: int = -1):
    need_c(request, x_token)
    online = [n for n, ts in LAST_SEEN.items() if now() - ts < 8]
    r = shown_round(round)
    return coordinator_view(r) | dict(online=online, joined=joined_info())


@app.get("/api/c/online")
def c_online(request: Request, x_token: str = Header(None)):
    need_c(request, x_token)
    return dict(version=G.S["version"], online=[n for n, ts in LAST_SEEN.items() if now() - ts < 8], joined=joined_info(),
                last_seen={n: ts for n, ts in LAST_SEEN.items()}, server_time=now())


@app.get("/api/c/preview/{country}")
def c_preview(country: str, request: Request, x_token: str = Header(None), round: int = None):
    need_c(request, x_token)
    G.country(country)
    return participant_view(country, shown_round(round))


async def body(request):
    return await request.json()


@app.post("/api/c/do/{action}")
async def c_do(action: str, request: Request, x_token: str = Header(None)):
    need_c(request, x_token)
    d = await request.json()
    A = admin_ops
    if action == "release": G.release_round(d["round"])
    elif action == "open_trading": G.open_trading(d["round"])
    elif action == "restore":
        S = json.loads(d["json"])
        if not isinstance(S, dict) or "config" not in S or "game" not in S:
            raise GameError("That is not a Mercatus backup file")
        with G.lock:
            G.S = S; G._migrate(); G.bump()
    elif action == "patents": G.set_patents(d["rows"])
    elif action == "allot_patent": G.allot_patent(d["id"], d["country"], d["price"])
    elif action == "unallot_patent": G.unallot_patent(d["id"])
    elif action == "clear_bid": G.clear_bid(d["id"], d["country"])
    elif action == "start_production": G.start_production(d["round"])
    elif action == "reopen_production": G.reopen_production(d["round"])
    elif action == "close": G.close_round(d["round"])
    elif action == "reopen_trading": G.reopen_trading(d["round"])
    elif action == "reset_round": G.reset_round(d["round"])
    elif action == "timer": G.set_timer(d["round"], d.get("minutes", 0))
    elif action == "publish_news": G.publish_news(int(d["id"]))
    elif action == "unpublish_news": G.unpublish_news(int(d["id"]))
    elif action == "save_news": return dict(ok=True, news=A.save_news(G, d))
    elif action == "delete_news": A.delete_news(G, int(d["id"]))
    elif action == "settings": A.set_settings(G, d)
    elif action == "round_cfg": A.set_round_cfg(G, d["round"], d)
    elif action == "countries": A.set_countries(G, d["rows"])
    elif action == "commodities": A.set_commodities(G, d["rows"])
    elif action == "prices": A.set_prices(G, d["round"], d["grid"])
    elif action == "prices_lock": A.set_prices_locked(G, bool(d["locked"]))
    elif action == "base_costs": A.set_base_costs(G, d["grid"])
    elif action == "targets": A.set_targets(G, d["round"], d["targets"])
    elif action == "country_target": A.set_country_target(G, d["round"], d["country"], d["commodity"], d.get("value"))
    elif action == "reset_country_targets": A.reset_country_targets(G, d["round"], d.get("country"))
    elif action == "can_make": A.set_can_make(G, d["round"], d["country"], d["commodity"], bool(d["on"]))
    elif action == "can_make_row": A.set_can_make_row(G, d["round"], d["country"], d["commodities"])
    elif action == "auto_assign": A.auto_assign_round(G, d["round"], d.get("per_country", 3))
    elif action == "copy_can_make": A.copy_can_make(G, d["src"], d["dst"])
    elif action == "rename_country": A.rename_country(G, d["old"], d["new"])
    elif action == "rename_commodity": A.rename_commodity(G, d["old"], d["new"])
    elif action == "add_country": A.add_country(G, d["name"], d.get("budget", 1_000_000))
    elif action == "delete_country": A.delete_country(G, d["name"])
    elif action == "add_commodity": A.add_commodity(G, d["name"], d.get("sector", ""), d.get("pollution", 0), d.get("price", 1000), d.get("target", 50))
    elif action == "delete_commodity": A.delete_commodity(G, d["name"])
    elif action == "set_qty":
        with G.lock:
            G.set_qty(d["country"], d["round"], d["qty"], by_coord=True)
    elif action == "lock_plan": G.lock_plan(d["country"], d["round"], bool(d.get("lock", True)), by_coord=True)
    elif action == "manual_trade": G.manual_trade(d["round"], d["a"], d["a_give"], d["a_qty"], d["b"], d["b_give"], d["b_qty"])
    elif action == "validate_trade": G.validate_trade(int(d["id"]))
    elif action == "void_trade": G.void_trade(int(d["id"]), d.get("note", ""))
    elif action == "cancel_offer": G.cancel_offer(None, int(d["id"]), by_coord=True)
    elif action == "adjust": A.add_adjustment(G, d["country"], d["round"], d["amount"], d.get("note", ""))
    elif action == "delete_adjust": A.delete_adjustment(G, int(d["id"]))
    elif action == "adaptability":
        with G.lock:
            G.country(d["country"])
            v = d.get("score")
            G.g["adaptability"][d["country"]] = None if v in (None, "") else max(0, min(10, float(v)))
            G.bump()
    elif action == "regen_codes": A.regen_codes(G)
    elif action == "kick":
        for t in [t for t, v in G.sessions.items() if v.get("role") == "p" and v.get("country") == d["country"]]:
            G.sessions.pop(t, None)
        LAST_SEEN.pop(d["country"], None)
        G.log(f"{d['country']} was logged out by the coordinator"); G.bump()
    elif action == "clear_joined":
        G.g["joined"] = {}; G.bump()
    elif action == "import": return dict(ok=True, notes=A.import_setup(G, d["b64"]))
    elif action == "reset_game": A.reset_game(G, full=False)
    elif action == "reset_all": A.reset_game(G, full=True)
    else:
        raise HTTPException(404, "unknown action")
    return dict(ok=True)


@app.get("/api/c/export/{what}")
def c_export(what: str, request: Request, t: str = Query(None)):
    need_c(request, t)
    if what == "setup":
        data = admin_ops.export_setup(G); name = "pit_setup.xlsx"
    elif what == "backup":
        with G.lock:
            data = json.dumps(G.S).encode(); name = "mercatus_backup.json"
        return Response(data, media_type="application/json", headers={"Content-Disposition": f'attachment; filename="{name}"'})
    elif what == "results":
        data = admin_ops.export_results(G); name = "pit_results.xlsx"
    else:
        raise HTTPException(404)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ips.add(s.getsockname()[0]); s.close()
    except Exception:
        pass
    try:
        for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(i[4][0])
    except Exception:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


@app.get("/api/c/network")
def c_network(request: Request, x_token: str = Header(None)):
    need_c(request, x_token)
    return dict(ips=lan_ips(), port=int(os.environ.get("PIT_PORT", "8010")), public_url=PUBLIC_URL["url"], coord_url=COORD_URL["url"])
