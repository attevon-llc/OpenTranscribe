#!/usr/bin/env bash
# `./opentr.sh doctor`: the read-only checks shared with opentranscribe.sh (scripts/lib/doctor.sh).
# Sourced by opentr.sh, never run on its own.

opentr_cmd_doctor() {
    shift
    reject_args doctor -- "$@" || return $?
    doctor_run "./opentr.sh"
}
