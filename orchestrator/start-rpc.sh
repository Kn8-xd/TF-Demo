#!/system/bin/sh
# Phone-side launcher: LD_LIBRARY_PATH always set (Module 3 rule).
export LD_LIBRARY_PATH=/data/local/tmp
# Threads: explicit, from the phone's own core count (6 on the M51).
# The binary defaults to 4; an unchosen default is a bug (C12).
exec /data/local/tmp/rpc-server -H 127.0.0.1 -t "$(nproc 2>/dev/null || echo 6)" "$@"