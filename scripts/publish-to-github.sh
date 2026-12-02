#!/usr/bin/env bash
# Publish Marquee to your PERSONAL GitHub account.
#
#   scripts/publish-to-github.sh                 # creates <you>/marquee (public)
#   scripts/publish-to-github.sh my-name         # different repository name
#   scripts/publish-to-github.sh --private       # private repo (in-app updates then need a public releases repo)
#
# What it does:
#   1. Makes sure the GitHub CLI is signed in, and asks you to confirm it's your personal account.
#   2. Commits with your GitHub no-reply address (ID+login@users.noreply.github.com), set only for
#      this repository, so no work email ends up in the history.
#   3. Uses gh for git credentials in this repository only (your global git config is untouched).
#   4. Creates the repository and pushes. CI runs the tests on GitHub.
#   5. Optionally tags v<version>, which builds the wheel + Raspberry Pi image as a GitHub Release.
set -euo pipefail
cd "$(dirname "$0")/.."

NAME="marquee"
VIS="--public"
for a in "$@"; do
  case "$a" in
    --private) VIS="--private" ;;
    --public) VIS="--public" ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    -*) echo "Unknown option: $a" >&2; exit 2 ;;
    *) NAME="$a" ;;
  esac
done

command -v git >/dev/null || { echo "git not found. Run: xcode-select --install" >&2; exit 1; }
command -v gh  >/dev/null || { echo "GitHub CLI not found. Run: brew install gh" >&2; exit 1; }

if ! gh auth status --hostname github.com >/dev/null 2>&1; then
  echo "Sign in with your PERSONAL GitHub account in the browser window that opens."
  gh auth login --hostname github.com --git-protocol https --web
fi

LOGIN=$(gh api user --jq .login)
USER_ID=$(gh api user --jq .id)
FULLNAME=$(gh api user --jq '.name // .login')
VERSION=$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' marquee/__init__.py)

echo
echo "GitHub accounts known to gh:"
gh auth status --hostname github.com 2>&1 | grep -E "account|Active" || true
echo
echo "  Active account : $LOGIN ($FULLNAME)"
echo "  Will create    : https://github.com/$LOGIN/$NAME  (${VIS#--})"
echo "  Commit author  : $FULLNAME <${USER_ID}+${LOGIN}@users.noreply.github.com>"
echo
read -r -p "Is '$LOGIN' your personal account? [y/N] " ok
case "$ok" in
  y|Y|yes|YES) ;;
  *) echo "Stopped. Switch with 'gh auth switch' (or 'gh auth login' to add your personal account), then re-run."; exit 1 ;;
esac

if gh repo view "$LOGIN/$NAME" >/dev/null 2>&1; then
  echo "https://github.com/$LOGIN/$NAME already exists. Re-run with another name: $0 <name>" >&2
  exit 1
fi

[ -d .git ] || git init -q -b main
git config user.name "$FULLNAME"
git config user.email "${USER_ID}+${LOGIN}@users.noreply.github.com"
# Repository-local credentials via gh (an empty value first clears inherited helpers such as a work keychain login).
git config --unset-all credential.https://github.com.helper 2>/dev/null || true
git config credential.https://github.com.helper ""
git config --add credential.https://github.com.helper "!gh auth git-credential"

git add -A
# Safety net: never publish local secrets or runtime data even if .gitignore was edited.
for f in .env config.yaml data data-demo; do
  git rm -r -q --cached --ignore-unmatch "$f" >/dev/null
done

if git rev-parse --verify -q HEAD >/dev/null; then
  git diff --cached --quiet || git commit -q -m "Update Marquee $VERSION"
else
  git commit -q -F - <<EOF
Marquee $VERSION: initial import

Home theater controller for Raspberry Pi 5 / Docker: activities, device
drivers (IP, Bluetooth, IR and RS-232 bridges), phone web app, Apple TV
remote, config editing from the UI, icons, and a flashable Pi image with
in-app updates from GitHub Releases.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
Claude-Session: https://claude.ai/code/session_016Udb2FfiCrTq3g85dP3Fyu
EOF
fi

gh repo create "$LOGIN/$NAME" "$VIS" --source=. --remote=origin --push \
  --description "Home theater control for Raspberry Pi and Docker: activities, IP/IR/Bluetooth drivers, phone web app"

echo
echo "Pushed: https://github.com/$LOGIN/$NAME"
echo "Tests:  https://github.com/$LOGIN/$NAME/actions"
echo
read -r -p "Build the first release now (tag v$VERSION: wheel + Raspberry Pi image, about 30-60 min)? [y/N] " rel
case "$rel" in
  y|Y|yes|YES)
    git tag -a "v$VERSION" -m "Marquee $VERSION"
    git push origin "v$VERSION"
    echo "Building: https://github.com/$LOGIN/$NAME/actions  (release appears under /releases when done)"
    ;;
  *) echo "Later: git tag -a v$VERSION -m 'Marquee $VERSION' && git push origin v$VERSION" ;;
esac
