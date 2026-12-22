#!/bin/sh
# fetch-plugin.sh <url> <sha256> <destination> [mirror url]
# Maven Central rate-limits shared CI addresses, with HTTP 429 or with a page served in place
# of the file. So a wrong checksum is retried like a failed request, and never accepted. The mirror
# is tried before each wait; it must give the same checksum.
set -eu
url=$1 sha256=$2 destination=$3 mirror=${4:-}
attempts=${FETCH_ATTEMPTS:-6}
delay=${FETCH_DELAY_SECONDS:-5}

fetch() {
  wget -q -T 60 -O "$destination" "$1" && echo "$sha256  $destination" | sha256sum -c -
}

for attempt in $(seq "$attempts"); do
  if fetch "$url"; then exit 0; fi
  if [ -n "$mirror" ]; then
    echo "$url failed; trying $mirror" >&2
    if fetch "$mirror"; then exit 0; fi
  fi
  [ "$attempt" -eq "$attempts" ] && break
  echo "attempt $attempt/$attempts failed for $url; retrying in ${delay}s" >&2
  sleep "$delay"
  delay=$((delay * 2))
done
rm -f "$destination"
echo "could not download $url with sha256 $sha256" >&2
exit 1
