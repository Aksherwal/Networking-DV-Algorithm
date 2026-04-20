#!/bin/sh
# deploy.sh — Create networks and launch all three routers

set -e

echo "==> Removing any stale router containers..."
docker rm -f router_a router_b router_c 2>/dev/null || true

echo "==> Creating virtual networks..."
# Use .254 as gateway so router IPs .1/.2 remain available for containers.
docker network create --subnet=10.0.1.0/24 --gateway=10.0.1.254 net_ab 2>/dev/null || echo "net_ab already exists"
docker network create --subnet=10.0.2.0/24 --gateway=10.0.2.254 net_bc 2>/dev/null || echo "net_bc already exists"
docker network create --subnet=10.0.3.0/24 --gateway=10.0.3.254 net_ac 2>/dev/null || echo "net_ac already exists"

echo "==> Building router image..."
docker build -t my-router .

echo "==> Starting Router A..."
docker run -d --name router_a --privileged \
  --network net_ab --ip 10.0.1.1 \
  -e MY_IP=10.0.1.1 \
  -e NEIGHBORS=10.0.1.2,10.0.3.2 \
  my-router
docker network connect --ip 10.0.3.1 net_ac router_a

echo "==> Starting Router B..."
docker run -d --name router_b --privileged \
  --network net_ab --ip 10.0.1.2 \
  -e MY_IP=10.0.1.2 \
  -e NEIGHBORS=10.0.1.1,10.0.2.2 \
  my-router
docker network connect --ip 10.0.2.1 net_bc router_b

echo "==> Starting Router C..."
docker run -d --name router_c --privileged \
  --network net_bc --ip 10.0.2.2 \
  -e MY_IP=10.0.2.2 \
  -e NEIGHBORS=10.0.2.1,10.0.3.1 \
  my-router
docker network connect --ip 10.0.3.2 net_ac router_c

echo ""
echo "All routers are running. Wait ~15 seconds for convergence, then run:"
echo "  ./test.sh"
