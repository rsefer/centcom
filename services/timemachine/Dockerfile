FROM debian:trixie-slim

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends samba samba-vfs-modules \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -M -u 1000 -s /usr/sbin/nologin timemachine

COPY --chmod=0755 entrypoint.sh /usr/local/bin/timemachine-entrypoint
ENTRYPOINT ["timemachine-entrypoint"]
