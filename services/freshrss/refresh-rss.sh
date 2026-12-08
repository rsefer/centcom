#!/bin/sh

set -e

# Unquoted on purpose: collapses the response onto one line for the cron log.
# shellcheck disable=SC2046
echo $(curl -Lv "http://localhost:8080/i/?c=feed&a=actualize&ajax=1")
