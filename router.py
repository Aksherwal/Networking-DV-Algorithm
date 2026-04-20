"""
A Distance-Vector Routing Daemon

Protocol : DV-JSON over UDP (port 5000)
Algorithm : Bellman-Ford with Split Horizon loop prevention
"""

import json
import logging
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional


# Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("router")

# Configuration (injected via Docker env vars)
MY_IP: str = os.getenv("MY_IP", "127.0.0.1")
NEIGHBORS: list[str] = [n for n in os.getenv("NEIGHBORS", "").split(",") if n]
PORT: int = int(os.getenv("PORT", "5000"))
BROADCAST_INTERVAL: float = float(os.getenv("BROADCAST_INTERVAL", "5"))  # seconds
ROUTE_TIMEOUT: float = float(os.getenv("ROUTE_TIMEOUT", "15"))  # seconds
INFINITY: int = 16  # RIP-standard "unreachable" metric (count-to-infinity ceiling)
PROTOCOL_VERSION: float = 1.0


# Data model
@dataclass
class RouteEntry:
    """A single row in the local routing table."""

    subnet: str
    distance: int
    next_hop: str  # IP of the neighbor used to reach this subnet
    learned_from: str  # IP of the neighbor who advertised this route
    last_updated: float = field(default_factory=time.time)

    def is_expired(self, timeout: float) -> bool:
        return (time.time() - self.last_updated) > timeout

    def __repr__(self) -> str:
        return (
            f"RouteEntry(subnet={self.subnet}, dist={self.distance}, "
            f"via={self.next_hop}, from={self.learned_from})"
        )


# Routing Table
# Key : subnet string e.g. "10.0.1.0/24"
# Value : RouteEntry

routing_table: Dict[str, RouteEntry] = {}
table_lock = threading.Lock()  # protects routing_table from concurrent access

# Helpers
def directly_connected_subnets() -> list[str]:
    """
    Return every subnet that MY_IP belongs to, derived from the NEIGHBORS list
    and the MY_IP address. In this topology each interface lives on a /24, so
    we reconstruct the network address by zeroing the last octet.
    """
    my_nets: list[str] = []
    # MY_IP itself may be on multiple subnets — one per interface.
    # We discover them by looking at the first three octets of MY_IP and each neighbor.
    seen: set[str] = set()
    for ip in [MY_IP] + NEIGHBORS:
        parts = ip.split(".")
        net = f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
        if net not in seen:
            seen.add(net)
            my_nets.append(net)
    return my_nets


def apply_kernel_route(subnet: str, via: str) -> None:
    """
    Push a route into the Linux kernel routing table.
    'ip route replace' is idempotent — safe to call repeatedly.
    """
    cmd = f"ip route replace {subnet} via {via}"
    ret = os.system(cmd)
    if ret != 0:
        log.warning("Kernel route update failed (exit %d): %s", ret, cmd)
    else:
        log.debug("Kernel: %s", cmd)


def remove_kernel_route(subnet: str) -> None:
    """Delete a route from the Linux kernel if it exists."""
    cmd = f"ip route del {subnet} 2>/dev/null"
    os.system(cmd)
    log.debug("Kernel removed route to %s", subnet)


def build_dv_packet(destination_neighbor: Optional[str] = None) -> bytes:
    """
    Serialise the local routing table into a DV-JSON UDP payload.

    Split Horizon: when destination_neighbor is given, omit any route that
    was learned FROM that specific neighbor — we must not advertise it back.
    """
    routes = []
    with table_lock:
        for entry in routing_table.values():
            # Split Horizon filter
            if destination_neighbor and entry.learned_from == destination_neighbor:
                continue
            routes.append(
                {
                    "subnet": entry.subnet,
                    "distance": entry.distance,
                }
            )

    packet = {
        "router_id": MY_IP,
        "version": PROTOCOL_VERSION,
        "routes": routes,
    }
    return json.dumps(packet).encode("utf-8")


def log_routing_table() -> None:
    """Pretty-print the current routing table to stdout."""
    with table_lock:
        if not routing_table:
            log.info("Routing table is empty.")
            return
        log.info("─── Routing Table (%s) ───────────────────", MY_IP)
        log.info(" %-20s %-5s %-16s %-16s", "Subnet", "Dist", "Next-Hop", "Learned-From")
        for entry in sorted(routing_table.values(), key=lambda e: e.subnet):
            log.info(
                " %-20s %-5d %-16s %-16s",
                entry.subnet,
                entry.distance,
                entry.next_hop,
                entry.learned_from,
            )
        log.info("─────────────────────────────────────────")



# Core Algorithm
def update_logic(neighbor_ip: str, routes_from_neighbor: list[dict]) -> None:
    """
    Bellman-Ford relaxation step.

    For every route advertised by a neighbor:
    new_distance = neighbor_distance + 1 (uniform link cost)

    Update the local table if:
    • We have never seen this subnet before, OR
    • The new path is shorter than the current best, OR
    • This neighbor is already our next-hop (so we must accept their update,
      even if it means a higher cost — they own that path).

    After updating, push changed routes into the Linux kernel.
    """
    changed = False

    with table_lock:
        for adv in routes_from_neighbor:
            subnet: str = adv.get("subnet", "")
            adv_dist: int = int(adv.get("distance", INFINITY))

            if not subnet:
                continue

            new_dist = adv_dist + 1  # one extra hop to reach neighbor

            # Clamp at INFINITY to prevent count-to-infinity runaway
            if new_dist >= INFINITY:
                # Treat as route withdrawal — if we were using this neighbor, remove route
                if subnet in routing_table and routing_table[subnet].next_hop == neighbor_ip:
                    log.info(
                        "Route WITHDRAWN: %s via %s (metric reached infinity)",
                        subnet,
                        neighbor_ip,
                    )
                    del routing_table[subnet]
                    remove_kernel_route(subnet)
                    changed = True
                continue

            existing = routing_table.get(subnet)

            if existing is None:
                # Brand-new subnet — add it
                routing_table[subnet] = RouteEntry(
                    subnet=subnet,
                    distance=new_dist,
                    next_hop=neighbor_ip,
                    learned_from=neighbor_ip,
                )
                apply_kernel_route(subnet, neighbor_ip)
                log.info("Route ADDED: %s dist=%d via=%s", subnet, new_dist, neighbor_ip)
                changed = True

            elif new_dist < existing.distance:
                # Strictly better path found
                existing.distance = new_dist
                existing.next_hop = neighbor_ip
                existing.learned_from = neighbor_ip
                existing.last_updated = time.time()
                apply_kernel_route(subnet, neighbor_ip)
                log.info("Route IMPROVED: %s dist=%d via=%s", subnet, new_dist, neighbor_ip)
                changed = True

            elif existing.next_hop == neighbor_ip:
                # Same neighbor — accept their update (could be a cost increase)
                if existing.distance != new_dist:
                    log.info(
                        "Route UPDATED (same hop): %s dist %d→%d via=%s",
                        subnet,
                        existing.distance,
                        new_dist,
                        neighbor_ip,
                    )
                    existing.distance = new_dist
                    changed = True
                existing.last_updated = time.time()

    if changed:
        log_routing_table()


def expire_stale_routes() -> None:
    """
    Periodically called to purge routes whose last_updated timestamp is older
    than ROUTE_TIMEOUT. This handles the case where a neighbor goes silent
    (crashed / disconnected) and never sends a withdrawal.
    """
    with table_lock:
        stale = [
            subnet
            for subnet, entry in routing_table.items()
            if entry.distance > 0 and entry.is_expired(ROUTE_TIMEOUT)
        ]
        for subnet in stale:
            log.warning("Route EXPIRED: %s (no update for %.0fs)", subnet, ROUTE_TIMEOUT)
            del routing_table[subnet]
            remove_kernel_route(subnet)



# Network Threads
def broadcast_updates() -> None:
    """
    Sender thread.
    Every BROADCAST_INTERVAL seconds, send a DV-JSON packet to each neighbor
    with Split Horizon applied (each neighbor gets a customised view).
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    log.info("Broadcast thread started. Sending to %d neighbor(s): %s", len(NEIGHBORS), NEIGHBORS)

    while True:
        for neighbor in NEIGHBORS:
            try:
                payload = build_dv_packet(destination_neighbor=neighbor)
                sock.sendto(payload, (neighbor, PORT))
                log.debug("Sent %d bytes to %s", len(payload), neighbor)
            except OSError as exc:
                log.error("Send error to %s: %s", neighbor, exc)

        expire_stale_routes()
        time.sleep(BROADCAST_INTERVAL)


def listen_for_updates() -> None:
    """
    Receiver thread (runs in main thread so exceptions surface immediately).
    Binds to PORT and blocks on recvfrom, dispatching each packet to update_logic.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", PORT))

    log.info("Listening for DV updates on UDP port %d …", PORT)

    while True:
        try:
            raw_data, (sender_ip, _) = sock.recvfrom(65535)
        except OSError as exc:
            log.error("Receive error: %s", exc)
            continue

        try:
            packet: dict = json.loads(raw_data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            log.warning("Malformed packet from %s: %s", sender_ip, exc)
            continue

        # Basic validation
        version = packet.get("version")
        router_id = packet.get("router_id", sender_ip)
        routes = packet.get("routes")

        if version != PROTOCOL_VERSION:
            log.warning("Ignoring packet from %s: unsupported version %s", sender_ip, version)
            continue

        if not isinstance(routes, list):
            log.warning("Ignoring packet from %s: 'routes' field is not a list", sender_ip)
            continue

        log.debug("Received %d route(s) from %s (router_id=%s)", len(routes), sender_ip, router_id)
        update_logic(neighbor_ip=sender_ip, routes_from_neighbor=routes)



# Initialisation
def initialise_routing_table() -> None:
    """
    Seed the routing table with directly connected subnets (distance = 0).
    These entries are permanent and are never expired or overwritten by neighbors.
    """
    for subnet in directly_connected_subnets():
        routing_table[subnet] = RouteEntry(
            subnet=subnet,
            distance=0,
            next_hop="0.0.0.0",  # directly reachable — no next hop needed
            learned_from="self",
        )
        log.info("Direct route: %s dist=0 (self)", subnet)

    log_routing_table()



# Entry Point
if __name__ == "__main__":
    log.info("=== Distance-Vector Router starting ===")
    log.info("MY_IP=%s NEIGHBORS=%s PORT=%d", MY_IP, NEIGHBORS, PORT)
    log.info(
        "BROADCAST_INTERVAL=%.1fs ROUTE_TIMEOUT=%.1fs INFINITY=%d",
        BROADCAST_INTERVAL,
        ROUTE_TIMEOUT,
        INFINITY,
    )

    if not NEIGHBORS:
        log.warning("No neighbors configured — router will only advertise its own subnets.")

    initialise_routing_table()

    # Start the broadcast thread as a daemon so it exits when the main thread does.
    broadcaster = threading.Thread(target=broadcast_updates, name="broadcaster", daemon=True)
    broadcaster.start()

    # Listen in the main thread (blocks forever).
    try:
        listen_for_updates()
    except KeyboardInterrupt:
        log.info("Shutting down.")