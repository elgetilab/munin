#!/bin/sh
# Copies the built page from /dist into the mounted /out (Dockerfile). The page is
# served while this runs, and browsers keep /assets for a year: so a file gets its name
# only when it is complete, and index.html comes after the files it names. Files of
# earlier builds stay; open tabs may still ask for them.
set -e
cd /dist
find . -type d | while read -r d; do mkdir -p "/out/$d"; done
{ find . -type f ! -path ./index.html; echo ./index.html; } | while read -r f; do
  cp -a "$f" "/out/${f%/*}/.new"
  mv -f "/out/${f%/*}/.new" "/out/$f"
done
echo 'chat UI published to /out'
