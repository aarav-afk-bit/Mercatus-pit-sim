import json, os, shutil, time
import wbapply
p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "game_state.json")
if os.path.exists(p):
    shutil.copy(p, p + ".bak-" + time.strftime("%Y%m%d%H%M%S"))
    S = json.load(open(p))
    wbapply.apply(S)
    json.dump(S, open(p, "w"))
    print("migrated", p, len(S["config"]["commodities"]), "commodities, locked =", S["config"]["prices_locked"])
else:
    print("no game_state.json yet - fresh games load the workbook automatically")
