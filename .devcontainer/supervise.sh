#!/bin/sh
# managed by template-core: runs a compose service's command and starts it again two seconds after it
# exits non-zero. Compose's `restart` policies come back with the Docker engine, without `dev`, so
# the services have none (D226). Usage: sh supervise.sh COMMAND [ARGS...]
# A stop signal goes to the command's whole process group, and this waits until the group has ended,
# as it does before a restart: no child in that group runs beside the next command. A child that
# starts its own session or group (setsid) is not in it, and is neither signalled nor waited for.
stopping=
trap 'stopping=1; kill -TERM "-$job" 2>/dev/null' TERM INT
while :; do
  setsid "$@" & # its own process group, which the signals and the clean-up below address
  job=$!
  [ -n "$stopping" ] && kill -TERM "-$job" 2>/dev/null # a signal that came before $job was set
  wait "$job"
  status=$?
  [ -n "$stopping" ] && wait "$job" # a trapped signal ends the first wait at once
  kill -TERM "-$job" 2>/dev/null # what the command left behind, such as watchfiles' worker
  while kill -0 "-$job" 2>/dev/null; do sleep 0.2; done
  [ -n "$stopping" ] && exit 0
  [ "$status" -eq 0 ] && exit 0
  sleep 2 &
  wait $! # a stop signal ends the pause
  [ -n "$stopping" ] && exit 0
done
