#!/system/bin/sh
# Phone-side launcher: LD_LIBRARY_PATH always set (Module 3 rule).
export LD_LIBRARY_PATH=/data/local/tmp
exec /data/local/tmp/rpc-server "$@"