#!/bin/bash
# Launch LibreOffice with debug logging.
#
# Adapted from mcp-libre/scripts/launch-lo-debug.sh.
#
# Usage:
#   ./scripts/launch-lo-debug.sh           # WARN+ERROR only
#   ./scripts/launch-lo-debug.sh --full    # +INFO (slow startup)
#   ./scripts/launch-lo-debug.sh --restore # Enable document recovery

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lo_paths.sh
source "$SCRIPT_DIR/lo_paths.sh"

FULL=false
NORESTORE=true
COMPONENT=""

for arg in "$@"; do
    case "$arg" in
        --full)    FULL=true ;;
        --restore) NORESTORE=false ;;
        --writer)  COMPONENT="--writer" ;;
        --calc)    COMPONENT="--calc" ;;
        --draw)    COMPONENT="--draw" ;;
        --impress) COMPONENT="--impress" ;;
        --math)    COMPONENT="--math" ;;
        -h|--help)
            echo "Usage: $0 [--full] [--restore] [--writer|--calc|--draw|--impress|--math]"
            echo "  --full    : verbose SAL_LOG (+INFO, slow startup)"
            echo "  --restore : enable document recovery on startup"
            echo "  --writer  : start LibreOffice Writer (default)"
            echo "  --calc    : start LibreOffice Calc"
            echo "  --draw    : start LibreOffice Draw"
            echo "  --impress : start LibreOffice Impress"
            echo "  --math    : start LibreOffice Math"
            exit 0
            ;;
    esac
done

LOG_FILE="$HOME/soffice-debug.log"
PLUGIN_LOG="$(lo_user_conf_dir)/user/writeragent_debug.log"

if $FULL; then
    export SAL_LOG="+INFO+WARN+ERROR"
    echo "[!] Full SAL_LOG - expect slow startup"
else
    export SAL_LOG="+WARN+ERROR"
fi

echo "SAL_LOG    = $SAL_LOG"
echo "LO stderr  -> $LOG_FILE"
echo "Plugin log -> $PLUGIN_LOG"

# Kill existing instances, then wait until they are really gone: launching
# into a profile that is still shutting down leaves a stale lock and the new
# soffice exits (or shows "already running") instead of opening a window.
pkill -f soffice 2>/dev/null
for _ in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f soffice >/dev/null 2>&1 || break
    sleep 1
done

LO_ARGS=""
if $NORESTORE; then
    LO_ARGS="--norestore"
    echo "Recovery disabled (--norestore, use --restore to enable)"
fi

SOFFICE=$(find_soffice)

if [ -z "$SOFFICE" ]; then
    echo "[X] soffice not found. Install LibreOffice first."
    exit 1
fi

if [ -n "$WRITERAGENT_SET_CONFIG" ]; then
    echo "Config overrides: $WRITERAGENT_SET_CONFIG"
fi

# An activated .venv in PATH makes soffice's embedded Python (pythonloader.cxx
# pythonInit) adopt the venv prefix, hide uno.py and abort in pyuno.
lo_scrub_venv_env

echo "Launching LibreOffice ($SOFFICE)..."
# setsid detaches soffice into its own session: a plain background child dies
# with the launching shell (terminal closed, make stopped, runner cleanup),
# which made `make deploy` report success while no office app stayed up.
WRITERAGENT_SET_CONFIG="${WRITERAGENT_SET_CONFIG:-}" setsid "$SOFFICE" $LO_ARGS ${COMPONENT:-"--writer"} </dev/null 2>"$LOG_FILE" &
echo "LibreOffice launched. Tail log: tail -f $LOG_FILE"
