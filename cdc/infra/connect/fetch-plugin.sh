#!/bin/sh
# fetch-plugin.sh <url> <sha256> <destination>
# Maven Central rate-limits shared CI addresses, with HTTP 429 or with a page served in place
# of the file. So a wrong checksum is retried like a failed request, and never accepted.
set -eu
url=$1 sha256=$2 destination=$3
attempts=${FETCH_ATTEMPTS:-6}
delay=${FETCH_DELAY_SECONDS:-5}

for attempt in $(seq "$attempts"); do
  if wget -q -T 60 -O "$destination" "$url" \
    && echo "$sha256  $destination" | sha256sum -c -; then
    exit 0
  fi
  [ "$attempt" -eq "$attempts" ] && break
  echo "attempt $attempt/$attempts failed for $url; retrying in ${delay}s" >&2
  sleep "$delay"
  delay=$((delay * 2))
done
rm -f "$destination"
echo "could not download $url with sha256 $sha256" >&2
exit 1
