# Agent web servers: a fixed port range on tailnet HTTPS — design (short)

Status: draft for approval · 2026-11-18 · split out of the HTML messages discussion; independent of the other four specs

## 1. Intent

Agents serve web apps (dashboards, tools, demos), and the user opens them in a browser. Today that works only by accident:
- **What the test agent `monday` did:** it bound `0.0.0.0:8080` inside the backend container. A leftover host container, `tutor-proxy` (Caddy, `100.79.132.111:80,8085 → backend:8080`), happened to forward to that port. The agent found this by probing.
- **The other fallback** is a Cloudflare quick tunnel, which puts the agent's server on the public internet.

The user wants a straightforward, deliberate way for an agent to serve something reachable from the browser.

## 2. Goals / non-goals / anti-goals

Goals
- **Ports 9000–9009** in the backend container are reachable at `https://ubuntu.taila0f05e.ts.net:<port>/`: tailnet-only, real HTTPS, apps served at the root path (absolute URLs and WebSockets work).
- `h.port(name)` leases a free port for this profile and returns `(port, url)`. The same `name` returns the same port again (stable across restarts of the agent's server). `h.ports` lists this profile's leases, and `h.release(name)` frees one.
- The system prompt tells agents to use this, and not to use tunnels or other ports.
- **Cleanup:** agent runs no longer receive `DOCKER_HOST`. `tutor-proxy` is removed (with the user's go-ahead at deploy time).

Non-goals
- Starting, supervising or restarting the agent's server (the agent does that, e.g. with `h.spawn`).
- UI for ports or embedding apps in messages (HTML messages are a separate spec, without embeds).
- More than 10 slots, or per-profile isolation beyond leasing.

Anti-goals
- Agent servers reachable from the public internet.
- Two profiles silently fighting over one port.

## 3. Approaches

| Approach | Trade-off | Outcome |
|---|---|---|
| **A. Published port range + `tailscale serve --https=<port>` per port on the host** | Apps run unmodified at the root path, with HTTPS and WebSockets; no proxy code. Costs a fixed number of slots and a one-time host setup. | **Chosen** |
| B. Backend forwarding route `/api/p/{name}/port/<port>/…` | No host setup and unlimited ports, but every app lives under a path prefix, so absolute URLs hit the harness API; it also needs HTTP and WebSocket proxy code. | Rejected |
| C. Cloudflare tunnels / ad-hoc host forwarders | Public exposure, or works only by luck. | Rejected |

## 4. File tree (overview of changes)

```
clm-harness/
├── specs/
│   └── 2026-11-18_agent-web-ports.md   # this document
├── compose.yaml                        # backend: ports "127.0.0.1:9000-9009:9000-9009"  (user's cpus/mem lines untouched)
├── .env                                # + PUBLIC_HOST=ubuntu.taila0f05e.ts.net, PORTS=9000-9009
├── lib/
│   ├── src/harness/__init__.py         # + port(name), ports, release(name); lease file under $DATA_DIR
│   └── tests/test_harness.py           # + lease/reuse/exhaustion/release, cross-profile
└── backend/
    ├── src/backend/
    │   ├── executor.py                 # agent_env: drop DOCKER_HOST
    │   └── prompts/system.md           # + "Serving web apps" section, API rows
    └── tests/test_executor.py          # + DOCKER_HOST not passed
```

## 5. Design

- **Leases:** `$DATA_DIR/.ports.json` = `{"9003": {"profile": "monday", "name": "dashboard", "ts": …}}`. It is read and written under `fcntl.flock` on a sibling `.ports.lock`, and is shared by all profiles. The profile is the name of `$HARNESS_DIR`'s parent folder.
- **`h.port(name)`:**
  - returns the existing lease for `(profile, name)` if there is one;
  - otherwise takes the lowest free port in `PORTS`;
  - otherwise raises `RuntimeError` listing who holds each port.
  - It returns `(port, f"https://{PUBLIC_HOST}:{port}/")`. The agent must bind `0.0.0.0:<port>`.
- **Profile deletion** (`Profiles.delete`) drops that profile's leases.
- **Host setup**, run once at deploy over SSH as `ubuntu` (no sudo needed, as with the UI):
  `for p in $(seq 9000 9009); do tailscale serve --bg --https=$p http://127.0.0.1:$p; done`.
  Compose binds the range to `127.0.0.1` only, so the ports are not reachable on the LAN or public IP without tailscale.
- **Cleanup at deploy** (ask the user first; it isn't ours): `docker rm -f tutor-proxy && docker volume rm tutorcfg`.
- **Prompt:** to serve a web app, call `url = h.port("name")[1]`, bind `0.0.0.0:<port>`, start the server as a job (`h.spawn`), and send the user the URL. Never use tunnels or other ports. The port stays yours until `h.release`.

## 6. Assumptions (my calls; check these)

- 10 slots (9000–9009).
- Leases never expire on their own; only `h.release` or deleting the profile frees them.
- `PUBLIC_HOST` comes from `.env`, so another host or provider only changes config.
- Nothing checks that the agent's server is actually up. A dead server shows the browser's error page.
