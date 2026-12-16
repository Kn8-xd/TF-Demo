#!/system/bin/sh
# Phone-side launcher: LD_LIBRARY_PATH always set (Module 3 rule).
export LD_LIBRARY_PATH=/data/local/tmp
# Threads: explicit, from the phone's own core count (6 on the M51).
# The binary defaults to 4; an unchosen default is a bug (C12).
# Host: $1, default IPv4 loopback. ggml RPC is IPv4-only, so there is
# no ::1 fallback. Port: $2, default 18080 — 50052 is bind-refused
# on some phones (Nord 4/CE4, proven 2026-12-16); phones that still
# block shell bind use the companion agent app (agent/README.md).
HOST="${1:-127.0.0.1}"
PORT="${2:-18080}"
USE_CACHE="${3:-1}"
CACHE_ARG=""
if [ "$USE_CACHE" = "1" ]; then
    AVAIL_KB=$(df -k /data/local/tmp 2>/dev/null | { read _hdr; read _fs _tot _used avail _rest; echo "$avail"; })
    case "$AVAIL_KB" in
        ''|*[!0-9]*) AVAIL_KB=0 ;;
    esac
    if [ "$AVAIL_KB" -ge 2097152 ]; then
        export LLAMA_CACHE=/data/local/tmp/.tf-rpc-cache
        mkdir -p "$LLAMA_CACHE" 2>/dev/null && CACHE_ARG="-c"
    fi
fi
exec /data/local/tmp/rpc-server -H "$HOST" -p "$PORT" -t "$(nproc 2>/dev/null || echo 6)" $CACHE_ARG