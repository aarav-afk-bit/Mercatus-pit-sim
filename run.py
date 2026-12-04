import os, sys, re, shutil, subprocess, threading, time, functools, uvicorn
print = functools.partial(print, flush=True)
import server


def find_cloudflared():
    p = shutil.which("cloudflared")
    if p:
        return p
    for cand in (r"C:\\Program Files (x86)\\cloudflared\\cloudflared.exe", r"C:\\Program Files\\cloudflared\\cloudflared.exe"):
        if os.path.exists(cand):
            return cand
    return None


def start_tunnel(port, key="url", label="PARTICIPANTS", store=None):
    store = store if store is not None else server.PUBLIC_URL
    exe = find_cloudflared()
    if not exe:
        print("  (cloudflared not found - only the Wi-Fi address will work)")
        return
    def run():
        try:
            proc = subprocess.Popen([exe, "tunnel", "--url", f"http://localhost:{port}", "--no-autoupdate"],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        except Exception as e:
            print("  could not start cloudflared:", e); return
        for line in proc.stdout:
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
            if m and not store[key]:
                store[key] = m.group(0)
                print("\n  >>> LINK FOR " + label + ":  " + m.group(0) + ("/coordinator" if store is server.COORD_URL else "") + "   <<<\n")
    threading.Thread(target=run, daemon=True).start()


if __name__ == "__main__":
    port = int(os.environ.get("PIT_PORT", "8010"))
    print("\n" + "=" * 62)
    print("  PIT TRADING SIMULATOR")
    print("=" * 62)
    print(f"  Coordinator (this laptop only):  http://localhost:{port}/coordinator")
    print(f"  Coordinator password:            {server.G.cfg['coordinator_password']}")
    for ip in server.lan_ips():
        print(f"  Same Wi-Fi participants:         http://{ip}:{port}/")
    if "--no-tunnel" not in sys.argv:
        print("  Starting Cloudflare link ... (the https://...trycloudflare.com address appears below in ~10 s)")
        start_tunnel(port)
        if "--no-coord-link" not in sys.argv:
            start_tunnel(port, "url", "COORDINATORS (password protected)", server.COORD_URL)
    print("=" * 62 + "\n")
    uvicorn.run(server.app, host="0.0.0.0", port=port, log_level="warning")
