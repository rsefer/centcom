FROM caddy:2-builder-alpine AS builder

# The plugin holds the AWS keys and runs in front of every app: move this tag by hand
# after reading its release notes (the current tag is the repository's head when it was pinned).
RUN xcaddy build \
    --with github.com/caddy-dns/route53@v1.6.3

FROM node:22-alpine AS dashboard

WORKDIR /app
COPY www/package.json www/package-lock.json ./
RUN npm ci
COPY www/ ./
RUN npm run build

FROM caddy:2-alpine

COPY --from=builder /usr/bin/caddy /usr/bin/caddy
COPY --from=dashboard /app/dist /usr/share/caddy
RUN mkdir -p /var/log/caddy
