#!/system/bin/sh
# Phone-side launcher: LD_LIBRARY_PATH always set (Module 3 rule).
export LD_LIBRARY_PATH=/data/local/tmp
# Threads: explicit, from the phone's own core count (6 on the M51).
# The binary defaults to 4; an unchosen default is a bug (C12).
# Host: $1, default IPv4 loopback. ggml RPC is IPv4-only, so there is
# no ::1 fallback: phones that block shell bind (Nord 4 / OxygenOS,
# Motorola A17) use the companion agent app instead (agent/README.md).
HOST="${1:-127.0.0.1}"
PORT="${2:-50052}"
exec /data/local/tmp/rpc-server -H "$HOST" -p "$PORT" -t "$(nproc 2>/dev/null || echo 6)"