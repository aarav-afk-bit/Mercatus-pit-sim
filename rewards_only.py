import json, os, shutil, time, wbapply
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_state.json")
shutil.copy(p, p + ".bak-" + time.strftime("%Y%m%d%H%M%S"))
S = json.load(open(p)); wbapply.rewards(S); json.dump(S, open(p, "w"))
print({r: (S["config"]["rounds"][r]["topup"], S["config"]["rounds"][r]["bonus_on"]) for r in "123"}, S["config"]["bonus_tiers"])
