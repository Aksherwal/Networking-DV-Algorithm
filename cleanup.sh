#!/bin/sh
# cleanup.sh — Remove all containers and networks from this project

echo "==> Stopping and removing containers..."
docker rm -f router_a router_b router_c 2>/dev/null || true

echo "==> Removing networks..."
docker network rm net_ab net_bc net_ac 2>/dev/null || true

echo "==> Done. Environment is clean."
