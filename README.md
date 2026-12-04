# Pit Trading Simulator (Mercatus)

Start:  double-click `start.bat`  (or `pip install -r requirements.txt` then `python run.py`)

- Coordinator (host laptop only): http://localhost:8010/coordinator   password: pit-admin (change in Setup)
- Participants open the http://<your-laptop-IP>:8010/ address printed in the console, pick their country and enter the join code
  (codes are in Setup -> Countries, or "Print join sheet"). Everyone must be on the same Wi-Fi/hotspot.
- If participants cannot connect: allow Python through Windows Firewall (private networks) when prompted.
- Game state autosaves to game_state.json - restarting the server resumes where you left off.
- Rounds 1-3 are built (normal, news flash, sustainability). Round 4 (auction) is a placeholder.


## Hosting on Render (no laptop Wi-Fi needed)
1. Push this folder to a GitHub repository.
2. On render.com: New > Blueprint > pick the repository. Render reads `render.yaml`.
3. When asked, type a strong coordinator password (`PIT_COORD_PASSWORD`).
4. Participants open `https://<your-service>.onrender.com`; coordinators open `https://<your-service>.onrender.com/coordinator`.
The game state is saved on the persistent disk (`/data`), so restarts and redeploys keep it. Keep it to one instance.
