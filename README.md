# Distance-vector router

A small routing daemon in Python, using only the standard library. Each router shares its table with its neighbours over UDP, works out the shortest paths with Bellman-Ford, and writes the winning routes into the Linux kernel, so ordinary traffic follows them.

The demo runs three routers in Docker, joined in a triangle. Stop one, and the others move to the path that still works.

```mermaid
graph LR
  A[Router A] ---|10.0.1.0/24| B[Router B]
  B ---|10.0.2.0/24| C[Router C]
  A ---|10.0.3.0/24| C
```

## Run it

You need Docker. The containers run as `--privileged`, because they change their own kernel routes.

```sh
sh deploy.sh    # three networks, three routers
sh test.sh      # routes, pings, then a router failure and recovery
sh cleanup.sh   # remove everything
```

To watch a route switch, check which way B reaches `10.0.3.0/24`, then stop that router:

```sh
docker exec router_b ip route show 10.0.3.0/24
docker stop router_a    # if the route is via 10.0.1.1; router_c if it is via 10.0.2.2
```

In one run, B moved from A to C 9 seconds after A stopped.

## How it works

- **Poisoned reverse:** a route is advertised back to the neighbour it came from as unreachable, which prevents two-router loops.
- **Triggered updates:** a changed route is sent at once, not at the next 5-second broadcast.
- **Failure:** a route not refreshed for 7.5 seconds gives way to any other path. After 15 seconds it is removed.
- **Counting to infinity** stops at 16 hops, as in RIP.
- **Links that come and go:** each router rescans its interfaces, so attached and detached networks are picked up while it runs.

## Settings

| Variable | Default | |
|---|---|---|
| `MY_IP` | `127.0.0.1` | this router's address |
| `NEIGHBORS` | none | neighbour addresses, separated by commas |
| `PORT` | `5000` | UDP port |
| `BROADCAST_INTERVAL` | `5` | seconds between updates |
| `ROUTE_TIMEOUT` | `15` | seconds before a silent route is removed |

## Limits

It's a learning project: updates aren't authenticated, every link costs 1, and interface discovery only looks at `10.0.x.x` addresses.
