#!/bin/sh

set -e

# Unquoted on purpose: collapses the response onto one line for the cron log.
# shellcheck disable=SC2046
# Fails quietly on an unhealthy FreshRSS, and gives up before the next 3-minute run starts.
echo $(curl -fsSL --max-time 120 "http://localhost:8080/i/?c=feed&a=actualize&ajax=1")
