#!/usr/bin/env bash
# Run as root on a Linux x86-64 Docker host. This restarts Docker.
set -euo pipefail
umask 022

release=20261214
sha512=d35b77097cb495e00b506532a66fd0459563cf20aee32df660eed4c51da48f4f39af2551b30cdca0d4e68c51c421ea78a92da22d6e6d4655d756887df9298181
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
archive="$work/gvisor.tar.bz2"
curl -fsSL --retry 3 -o "$archive" \
  "https://storage.googleapis.com/gvisor/releases/release/$release/x86_64/gvisor.tar.bz2"
echo "$sha512  $archive" | sha512sum -c -

# Docker uses runsc directly. Keep the verified sidecars next to it and forbid extra downloads.
tar --no-same-owner -xjf "$archive" -C /usr/local/bin runsc gvisor-bin
/usr/local/bin/runsc --version
/usr/local/bin/runsc install --download-sidecars=NEVER --require-sidecars=ALWAYS
systemctl restart docker
runtime=$(docker info --format '{{(index .Runtimes "runsc").Path}}')
if [[ $runtime != /usr/local/bin/runsc ]]; then
  echo "Docker did not register /usr/local/bin/runsc as the runsc runtime." >&2
  exit 1
fi
