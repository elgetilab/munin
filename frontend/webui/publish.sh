#!/bin/sh
# Copies the built page from /dist into the mounted /out (Dockerfile). The page is
# served while this runs, and browsers keep /assets for a year: so a file gets its name
# only when it is complete, and index.html comes after the files it names. Files of
# earlier builds stay; open tabs may still ask for them.
#
# An installation's own name, logo, colours and links are written into index.html and
# manifest.json on the way (docs/PRODUCT-NAME.md), so that one build serves all. Without
# any, both are copied as they are. In embedded mode the gateway writes the same
# (host_page.py), and the services check the settings more closely (product.py).
set -e
export LC_ALL=C
DIST="${DIST:-/dist}" OUT="${OUT:-/out}" BRAND="${BRAND:-/brand}"
trimmed() { printf %s "$1" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//'; }
name="$(trimmed "${MUNIN_PRODUCT_NAME:-}")" logo="$(trimmed "${MUNIN_LOGO:-}")"
dark="$(trimmed "${MUNIN_ACCENT_DARK:-}")" light="$(trimmed "${MUNIN_ACCENT_LIGHT:-}")"
contact="$(trimmed "${MUNIN_CONTACT_URL:-}")" imprint="$(trimmed "${MUNIN_IMPRINT_URL:-}")"
privacy="$(trimmed "${MUNIN_PRIVACY_URL:-}")"
[ "$name" != Munin ] || name=""      # the default, written out

refuse() { echo "The page is not published: $1" >&2; exit 1; }
# Bytes above 127 are letters of other alphabets here.
[ "$(printf %s "$name" | tr -d 'A-Za-z0-9 .+\200-\377-' | wc -c)" -eq 0 ] \
    || refuse "MUNIN_PRODUCT_NAME: '$name' has a character other than letters, digits, spaces, dots, plus signs and hyphens."
case "$name" in [.+-]*|*"  "*)
    refuse "MUNIN_PRODUCT_NAME: '$name' does not begin with a letter or digit, or has two spaces in a row." ;;
esac
# Characters that cannot be seen: U+0080 to U+00A0, U+00AD, U+2000 to U+206F, U+FEFF.
printf %s "$name" | od -An -v -tx1 | tr -d ' \n' | sed 's/../ &/g' \
    | grep -Eq ' c2 (8.|9.|a0|ad)| e2 80| e2 81 [89a]| ef bb bf' \
    && refuse "MUNIN_PRODUCT_NAME: '$name' has a character that cannot be seen."
[ "$(printf %s "$name" | tr -d '\200-\277' | wc -c)" -le 40 ] || refuse "MUNIN_PRODUCT_NAME: '$name' has more than 40 characters."
for colour in "$dark" "$light"; do
    [ -z "$colour" ] || { [ "${#colour}" = 7 ] && [ -z "$(printf %s "$colour" | sed 's/^#[0-9A-Fa-f]*$//')" ]; } \
        || refuse "MUNIN_ACCENT_DARK, MUNIN_ACCENT_LIGHT: '$colour' is not a colour like #0a5cb8."
done
[ -n "$dark$light" ] && [ "${#dark}" != "${#light}" ] \
    && refuse "MUNIN_ACCENT_DARK and MUNIN_ACCENT_LIGHT belong together. Set both or neither."
if [ -n "$logo" ]; then
    case "$logo" in
        [!A-Za-z0-9]*|*[!A-Za-z0-9._-]*) refuse "MUNIN_LOGO: '$logo' is not the name of a file in MUNIN_BRAND_DIR." ;;
        *.svg) type=image/svg+xml ;; *.png) type=image/png ;; *.webp) type=image/webp ;;
        *.jpg|*.jpeg) type=image/jpeg ;;
        *) refuse "MUNIN_LOGO: '$logo' is not an svg, png, webp or jpg file." ;;
    esac
    [ -f "$BRAND/$logo" ] || refuse "MUNIN_LOGO: there is no file $logo in MUNIN_BRAND_DIR."
fi
for link in "$contact" "$imprint" "$privacy"; do
    [ "$(printf %s "$link" | tr -d 'A-Za-z0-9._~:/?#@!&()*+,;=%[]-' | wc -c)" -eq 0 ] \
        || refuse "MUNIN_..._URL: '$link' has a space, a quote or another character that is in no address."
    case "$link" in ''|https://?*|http://?*|mailto:?*) ;;
        *) refuse "MUNIN_..._URL: '$link' does not begin with https://." ;;
    esac
    rest="${link#https://}"; rest="${rest#http://}"; rest="${rest#mailto:}"
    [ "${#rest}" -le 300 ] || refuse "MUNIN_..._URL: '$link' has more than 300 characters."
done
for link in "$imprint" "$privacy"; do
    case "$link" in mailto:*) refuse "MUNIN_IMPRINT_URL, MUNIN_PRIVACY_URL: '$link' does not begin with https://." ;; esac
done

named() {
    awk -v name="${name:-Munin}" -v logo="$logo" -v dark="$dark" -v light="$light" \
        -v contact="$contact" -v imprint="$imprint" -v privacy="$privacy" '
    # A & in the replacement means the match in awk, so this does not use sub().
    function meta(key, value,    tag, at) {
        tag = "<meta name=\"munin-" key "\" content=\""
        at = index($0, tag)
        if (!at) return
        gsub(/&/, "\\&amp;", value)
        $0 = substr($0, 1, at - 1) tag value "\">"
        done++
    }
    { meta("product", name); meta("logo", logo); meta("contact", contact); meta("imprint", imprint); meta("privacy", privacy) }
    /<title>.*<\/title>/ { print "    <title>Chat - " name "</title>"; done++; next }
    logo && /<link rel="(icon|apple-touch-icon)"/ { sub(/ (type|href)=.*/, " href=\"/brand/" logo "\">") }
    /<\/head>/ {
        at = index($0, "</head>")
        printf "%s", substr($0, 1, at - 1) "<!--brand-->"
        if (dark) printf "%s", "<style>:root{--brand-dark:" dark ";--brand-light:" light "}</style><link rel=\"stylesheet\" href=\"/shared/brand-colors.css\">"
        if (logo) printf "%s", "<style>:root{--brand-logo:url(\"/brand/" logo "\")}</style><link rel=\"stylesheet\" href=\"/shared/brand-logo.css\">"
        printf "%s", "<!--/brand-->"
        $0 = substr($0, at)
    }
    { print }
    END { if (done != 6) exit 1 }' "$1"
}

named_manifest() {
    set -- "$1" -e "s/\"Munin AI\"/\"${name:-Munin AI}\"/" -e "s/\"Munin\"/\"${name:-Munin}\"/"
    [ -z "$logo" ] || set -- "$@" -e "s#/icons/munin-[0-9]*\.png#/brand/$logo#" -e "s#image/png#$type#" \
        -e 's/"[0-9]*x[0-9]*"/"any"/' -e 's/any maskable/any/'
    file="$1"; shift
    sed "$@" "$file"
}

own="$name$logo$dark$contact$imprint$privacy"
cd "$DIST"
find . -type d | while read -r d; do mkdir -p "$OUT/$d"; done
{ find . -type f ! -path ./index.html; echo ./index.html; } | while read -r f; do
  new="$OUT/${f%/*}/.new"
  cp -a "$f" "$new"
  if [ -n "$own" ]; then
    case "$f" in
      ./index.html) named "$f" > "$new" || refuse "index.html is not in the form this script knows." ;;
      ./manifest.json) named_manifest "$f" > "$new" ;;
    esac
  fi
  mv -f "$new" "$OUT/$f"
done
echo 'chat UI published to /out'
