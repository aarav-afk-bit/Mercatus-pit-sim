import json, os, shutil, time
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_state.json")
shutil.copy(p, p + ".bak-" + time.strftime("%Y%m%d%H%M%S"))
S = json.load(open(p)); cfg = S["config"]; names = [c["name"] for c in cfg["commodities"]]
for r in cfg["can_make"]:
    for k in cfg["can_make"][r]:
        cfg["can_make"][r][k] = list(names)
json.dump(S, open(p, "w")); print("all countries can make all", len(names), "commodities")
