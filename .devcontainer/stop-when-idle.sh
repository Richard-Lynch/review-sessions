#!/bin/sh
# managed by template-core: stop an unused checkout's stack, leaving its data in place.
# https://github.com/Richard-Lynch/template-core/issues/574
#
# Usage: sh stop-when-idle.sh [env-file]. It is the command of the dev service.
#
# What counts as use: a process in a session other than this script's. The entrypoint, this script
# and the devcontainer features share session 1. A bridged command, a shell, an editor's server
# and anything started with `docker exec` each have a session of their own. So have a one-off
# container and an exec in another service, which Docker is asked about.
# A process that came and went between two looks leaves no session behind, but it takes a pid.
# The last pid in /proc/loadavg tells: if it moved by more than this script's own `sleep`, something
# ran. Use of any kind resets the idle time and the count of failures to ask Docker.
#
# The order of a stop. First the marker is written: a command that starts now is refused. Then the
# sessions are looked at again, so a command that began before the marker is seen. Then Docker is
# asked for the other services, and the sessions are looked at once more. Only then are they
# stopped. `dev` ends last, because this script is its process 1: it exits when the rest are down.
# Every function is defined before main runs, so the file can be deleted while this runs.
#
# IDLE_PROC, IDLE_MARKER, IDLE_CHECK_SECONDS and IDLE_RETRY_SECONDS are seams for the tests, not
# user settings.

main() {
    env_file=${1:-.env}
    interval=${IDLE_CHECK_SECONDS:-30}
    proc=${IDLE_PROC:-/proc}
    marker=${IDLE_MARKER:-/dev/shm/template-core-stopping}
    minutes=60 idle=0 failures=0 warned=no
    read_stat "$$"
    own_session=$session
    last_pid
    # Before the first sleep: the folder can go before it ends, and the built-in value would stand.
    read_setting
    while :; do
        previous=$last
        sleep "$interval" &
        sleeper=$!
        wait "$sleeper"
        read_setting
        busy=no
        if in_use; then busy=yes; fi
        last_pid
        # Even a process that has already exited consumes a pid.
        if [ "$busy" = yes ] || [ "$sleeper" -ne $((previous + 1)) ] || [ "$last" != "$sleeper" ]; then
            idle=0 failures=0
        else
            idle=$((idle + interval))
        fi
        if [ "$minutes" -eq 0 ]; then idle=0; fi
        if [ "$minutes" -gt 0 ] && [ "$idle" -ge $((minutes * 60)) ]; then
            if [ -z "${CHECKOUT_ID:-}" ]; then
                if [ "$warned" = no ]; then
                    echo "devcontainer idle: CHECKOUT_ID is empty; stopping nothing" >&2
                    warned=yes
                fi
                idle=0
                continue
            fi
            # Not `:`: a failed redirection on a special builtin ends dash. No subshell either, which
            # would take a pid and look like use.
            if ! true > "$marker"; then
                echo "devcontainer idle: can't write the marker; stopping nothing" >&2
                idle=0
                continue
            fi
            busy=no
            if in_use; then busy=yes; fi
            last_pid
            if [ "$busy" = yes ] || [ "$last" != "$sleeper" ]; then
                rm -f "$marker"
                idle=0 failures=0
            else
                docker_ok=yes
                other_containers || docker_ok=no
                # Docker's own processes consume pids, so only the session scan works here.
                busy=no
                if in_use; then busy=yes; fi
                if [ "$busy" = yes ] || { [ "$docker_ok" = yes ] && [ "$other_busy" = yes ]; }; then
                    rm -f "$marker"
                    idle=0 failures=0
                elif [ "$docker_ok" = yes ]; then
                    failures=0
                    echo "devcontainer idle: stopping the stack"
                    if [ -n "$others" ]; then stop_others; fi
                    exit 0
                else
                    failures=$((failures + 1))
                    if [ "$failures" -ge 3 ]; then
                        # The marker stays: commands are refused until dev has ended.
                        echo "devcontainer idle: can't ask Docker; stopping dev; run \`make down\`" >&2
                        exit 0
                    fi
                    rm -f "$marker"
                fi
            fi
            last_pid
        fi
    done
}

read_setting() {
    # A missing or partially written file keeps the last complete value.
    [ -r "$env_file" ] || return
    while IFS= read -r line; do
        case $line in
            IDLE_STOP_MINUTES=*)
                value=${line#IDLE_STOP_MINUTES=}
                # Whole minutes, at most six digits, no leading zero ("08" is not a number to dash).
                case $value in
                    ''|*[!0-9]*|0?*|???????*) ;;
                    *) minutes=$value ;;
                esac ;;
        esac
    done < "$env_file"
}

last_pid() {
    read -r _ _ _ _ last < "$proc/loadavg"
    # Arithmetic on anything else ends dash.
    case $last in ''|*[!0-9]*) last=0 ;; esac
}

read_stat() {
    session='' state=''
    { IFS= read -r stat < "$proc/$1/stat"; } 2>/dev/null || return
    stat=${stat##*) }
    # shellcheck disable=SC2086 # Split fields after the command, which may contain ')'.
    set -- $stat
    state=$1 session=$4
}

in_use() {
    for path in "$proc"/[0-9]*/stat; do
        pid=${path%/stat}; pid=${pid##*/}
        read_stat "$pid"
        if [ -n "$session" ] && [ "$state" != Z ] && [ "$session" != "$own_session" ]; then
            return 0
        fi
    done
    return 1
}

selected_docker() {
    if [ "$docker_mode" = sudo ]; then
        timeout 60 sudo -n docker -H "${DOCKER_HOST:-unix:///var/run/docker.sock}" "$@"
    else
        timeout 60 docker -H "${DOCKER_HOST:-unix:///var/run/docker.sock}" "$@"
    fi
}

# Up to three tries: the marker stays, so commands are refused meanwhile. A container that went
# since the list was made fails `docker stop` for the rest too, so each retry names only those
# that still run. `dev` ends after this, whatever happened.
stop_others() {
    tries=0
    while [ "$tries" -lt 3 ]; do
        tries=$((tries + 1))
        # shellcheck disable=SC2086 # Each container id is an argument.
        selected_docker stop $others >/dev/null 2>&1 && return 0
        still_running || return 0
        sleep "${IDLE_RETRY_SECONDS:-2}"
    done
    echo "devcontainer idle: can't stop $others: they may still run; run \`make down\`" >&2
}

# Narrows $others to the containers that run. Fails, leaving it as it was, if Docker doesn't say.
still_running() {
    filters=''
    for id in $others; do filters="$filters --filter id=$id"; done
    # shellcheck disable=SC2086 # Each filter is two arguments.
    running=$(selected_docker ps --quiet $filters 2>/dev/null) || return 0
    # shellcheck disable=SC2086 # One line, one space between the ids.
    set -- $running
    others=$*
    [ -n "$others" ]
}

other_containers() {
    # Docker's templates have two braces in a row, which copier would take for its own syntax.
    open='{' close='}'
    ps_format="$open$open.ID$close$close $open$open.Label \"com.docker.compose.service\"$close$close"
    ps_format="$ps_format $open$open.Label \"com.docker.compose.oneoff\"$close$close"
    docker_mode=plain
    listing=$(selected_docker ps --filter "label=com.docker.compose.project=$CHECKOUT_ID" \
        --format "$ps_format" 2>/dev/null) || {
        docker_mode=sudo
        listing=$(selected_docker ps --filter "label=com.docker.compose.project=$CHECKOUT_ID" \
            --format "$ps_format" 2>/dev/null) || return 1
    }
    others='' other_busy=no
    while IFS=' ' read -r id service oneoff; do
        [ -n "$id" ] || continue
        if [ "$oneoff" = True ] || [ "$oneoff" = true ]; then other_busy=yes; fi
        if [ "$service" != dev ] || [ "$oneoff" = True ] || [ "$oneoff" = true ]; then
            others="$others $id"
        fi
    done <<END
$listing
END
    if [ -n "$others" ]; then
        # shellcheck disable=SC2086 # Each container id is an argument.
        counts=$(selected_docker inspect -f "$open${open}len .ExecIDs$close$close" $others 2>/dev/null) || return 1
        for count in $counts; do
            [ "$count" = 0 ] || other_busy=yes
        done
    fi
}

main "$@"
