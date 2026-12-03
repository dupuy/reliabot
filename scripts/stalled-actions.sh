#!/bin/sh
#
# This information is also available at:
#
# https://github.com/dupuy/reliabot/actions?query=is%3Aaction_required
# https://github.com/dupuy/reliabot/actions?query=is%3Apending
# https://github.com/dupuy/reliabot/actions?query=is%3Awaiting
#
CANCEL=false
STATES=
ALL_STATES="action_required pending waiting"

usage() {
  echo "Usage: $0 [--cancel] [$ALL_STATES]"
  echo "  (or any initial prefix of the states, like 'act' or 'p')"
}
while [ $# -gt 0 ]; do
  case $1 in
    --cancel) CANCEL=true; shift; continue ;;
    --dry) CANCEL=:; shift; continue ;;
    -h|--h*) usage; exit ;;
  esac

  MATCH=false
  for STATE in action_required pending waiting; do
    case "$STATE" in
      ${1}*) STATES="$STATES $STATE"; MATCH=true; break ;;
    esac
  done
  if ! "$MATCH"; then
    echo "Unrecognized argument $1" >&2
    usage
    exit 1
  fi
  shift
done
if [ -z "$STATES" ]; then
  STATES=$ALL_STATES
fi

status() {
  OUT=$(gh run list --status "$1" --json url -q '.[].url' | sed 's/$/ '"$1"'/')
  if [ -n "$OUT" ]; then
    echo "${1}:"
    echo "$OUT"
    if "$2"; then
      gh run list --status "$1" --json databaseId --jq '.[].databaseId' |
      while read -r ID; do
        echo "canceling $ID"
        if [ true = "$CANCEL" ]; then
          gh run cancel "$ID"  || exit 1
        fi
      done
      IFS=$OFS
    fi
  fi
}

for STATE in $STATES; do
  status "$STATE" "$CANCEL"
done
