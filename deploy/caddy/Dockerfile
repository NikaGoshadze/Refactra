# Build the stock command with the patched Go toolchain and locked modules.
FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS build
WORKDIR /build
ENV CGO_ENABLED=0 GOTOOLCHAIN=local
COPY go.mod go.sum ./
RUN version="$(go list -mod=readonly -m -f '{{.Version}}' github.com/caddyserver/caddy/v2)" && \
    go build -mod=readonly -trimpath \
        -ldflags="-s -w -X github.com/caddyserver/caddy/v2.CustomVersion=$version" \
        -o /caddy github.com/caddyserver/caddy/v2/cmd/caddy && \
    go mod verify && \
    test "$(/caddy version)" = "$version" && \
    cp "$(go list -m -f '{{.Dir}}' github.com/caddyserver/caddy/v2)/LICENSE" /LICENSE

FROM scratch
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /LICENSE /usr/share/licenses/caddy/LICENSE
COPY --from=build /caddy /usr/bin/caddy
ENV XDG_CONFIG_HOME=/config XDG_DATA_HOME=/data
WORKDIR /srv
ENTRYPOINT ["/usr/bin/caddy"]
CMD ["run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
