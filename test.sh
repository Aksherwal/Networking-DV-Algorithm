#!/bin/sh
# test.sh — Verify routing convergence and test link failure recovery

require_running() {
	container="$1"
	if ! docker inspect "$container" >/dev/null 2>&1; then
		echo "ERROR: $container does not exist. Run ./deploy.sh first."
		exit 1
	fi

	running="$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null || echo false)"
	if [ "$running" != "true" ]; then
		echo "ERROR: $container exists but is not running. Run ./cleanup.sh then ./deploy.sh."
		exit 1
	fi
}

preflight() {
	echo "==> Preflight: checking router containers are running..."
	require_running router_a
	require_running router_b
	require_running router_c
}

section() {
	echo ""
	echo "================================================"
	echo " $1"
	echo "================================================"
}

get_next_hop() {
	container="$1"
	subnet="$2"
	docker exec "$container" sh -lc "ip route show $subnet" | awk '{for (i=1;i<=NF;i++) if ($i=="via") {print $(i+1); exit}}'
}

show_routes() {
	name="$1"
	container="$2"
	echo ""
	echo "--- $name routing table ---"
	docker exec "$container" sh -lc 'ip route show | awk "{printf \"%-38s %-28s %s\\n\", \$1, \$2 \" \" \$3 \" \" \$4, \$5 \" \" \$6 \" \" \$7}"'
}

show_recent_logs() {
	name="$1"
	container="$2"
	echo ""
	echo "--- Recent $name logs ---"
	docker logs --since 1m "$container" | tail -n 20
}

show_route_events() {
	name="$1"
	container="$2"
	echo ""
	echo "--- Key $name route events ---"
	docker logs "$container" 2>&1 | grep -E "Route (ADDED|IMPROVED|UPDATED|EXPIRED|WITHDRAWN)" || true
}

preflight

section "TEST 1: Check routing tables on all routers"
show_routes "Router A" router_a
show_routes "Router B" router_b
show_routes "Router C" router_c

section "TEST 2: Ping across routers (end-to-end reachability)"

echo ""
echo "--- Router A pinging 10.0.2.1 (Router B on net_bc) ---"
docker exec router_a ping -c 3 10.0.2.1 && echo "PASS" || echo "FAIL"

echo ""
echo "--- Router A pinging 10.0.3.2 (Router C on net_ac) ---"
docker exec router_a ping -c 3 10.0.3.2 && echo "PASS" || echo "FAIL"

echo ""
echo "--- Router B pinging 10.0.3.1 (Router A on net_ac) ---"
docker exec router_b ping -c 3 10.0.3.1 && echo "PASS" || echo "FAIL"

section "TEST 3: Simulate Router C failure"
echo "Expected result: Router B should expire the path through C, then relearn 10.0.3.0/24 via Router A."
before_hop="$(get_next_hop router_b 10.0.3.0/24)"
echo "Router B next-hop to 10.0.3.0/24 before stop: ${before_hop:-none}"

echo "Stopping Router C..."
docker stop router_c

echo "Waiting 20 seconds for route timeout and reconvergence..."
sleep 20

show_routes "Router A after Router C stops" router_a
show_routes "Router B after Router C stops" router_b
show_route_events "Router B" router_b

after_hop="$(get_next_hop router_b 10.0.3.0/24)"
echo ""
echo "Router B next-hop to 10.0.3.0/24 after stop: ${after_hop:-none}"
if [ "$before_hop" = "10.0.2.2" ] && [ "$after_hop" = "10.0.1.1" ]; then
	echo "FAILOVER CHECK: PASS (switched from C to A after C failure)."
elif [ "$before_hop" = "10.0.1.1" ] && [ "$after_hop" = "10.0.1.1" ]; then
	echo "FAILOVER CHECK: WARN (already on alternate path before failure; no visible switch this run)."
elif [ -n "$after_hop" ]; then
	echo "FAILOVER CHECK: WARN (route stayed valid, but transition differed: ${before_hop:-none} -> $after_hop)."
else
	echo "FAILOVER CHECK: FAIL (no route to 10.0.3.0/24 on Router B after failure)."
fi

section "TEST 4: Restore Router C and verify recovery"
echo "Expected result: Router B should have a valid 1-hop path to 10.0.3.0/24 (via 10.0.2.2 or via 10.0.1.1)."
docker start router_c
echo "Waiting 15 seconds for re-convergence..."
sleep 15

show_routes "Router A after Router C restarts" router_a
show_routes "Router B after Router C restarts" router_b
show_route_events "Router B" router_b

recover_hop="$(get_next_hop router_b 10.0.3.0/24)"
echo ""
echo "Router B next-hop to 10.0.3.0/24 after restart: ${recover_hop:-none}"
if [ "$recover_hop" = "10.0.2.2" ] || [ "$recover_hop" = "10.0.1.1" ]; then
	echo "RECOVERY CHECK: PASS (valid 1-hop route present after Router C restart)."
else
	echo "RECOVERY CHECK: FAIL (missing or unexpected route to 10.0.3.0/24 after restart)."
fi
