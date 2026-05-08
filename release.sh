#!/usr/bin/env bash
# release.sh — Squash and push a clean release to github.com/pipeline-iq/agent
#
# Usage:
#   bash release.sh 1.0.0              # tag + squash push to public remote
#   bash release.sh 1.0.0 --dry-run   # preview only, no push

set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${CYAN}  →  $*${NC}"; }
success() { echo -e "${GREEN}  ✓  $*${NC}"; }
warn()    { echo -e "${YELLOW}  ⚠  $*${NC}"; }
die()     { echo -e "${RED}  ✗  $*${NC}" >&2; exit 1; }

VERSION="${1:-}"
DRY_RUN=false
[[ "${2:-}" == "--dry-run" ]] && DRY_RUN=true

[[ -z "${VERSION}" ]] && die "Usage: bash release.sh <version> [--dry-run]   e.g. bash release.sh 1.2.0"

# Validate semver-ish
[[ "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Version must be semver: X.Y.Z"

TAG="v${VERSION}"
RELEASE_BRANCH="release/${TAG}"
PUBLIC_REMOTE="public"

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║   Pipeline-IQ Agent  —  Release ${TAG}       ${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════╝${NC}"
echo ""

# ── Sanity checks ─────────────────────────────────────────────────────────────
[[ -d .git ]] || die "Not a git repo."

if ! git remote get-url "${PUBLIC_REMOTE}" &>/dev/null; then
    die "'${PUBLIC_REMOTE}' remote not found. Run:\n  git remote add public https://github.com/pipeline-iq/agent.git"
fi

# Ensure clean working tree
if [[ -n "$(git status --porcelain)" ]]; then
    die "Uncommitted changes. Commit or stash first."
fi

CURRENT_BRANCH=$(git branch --show-current)
info "Current branch : ${CURRENT_BRANCH}"
info "Release tag    : ${TAG}"
info "Public remote  : $(git remote get-url ${PUBLIC_REMOTE})"
echo ""

# ── Update version in setup.py ────────────────────────────────────────────────
info "Bumping version to ${VERSION} in setup.py..."
sed -i "s/version=\"[0-9]*\.[0-9]*\.[0-9]*\"/version=\"${VERSION}\"/" setup.py
git diff --stat setup.py

if [[ "${DRY_RUN}" == "true" ]]; then
    warn "Dry-run — stopping here. No commits or pushes made."
    git checkout setup.py
    exit 0
fi

# Commit version bump to personal repo first
git add setup.py
git commit -m "chore: bump version to ${VERSION}" --allow-empty
git push origin "${CURRENT_BRANCH}"
success "Version bump committed to origin"

# ── Create squashed release branch ───────────────────────────────────────────
info "Creating squashed release branch ${RELEASE_BRANCH}..."

# Get the last tag (or root) to squash from
LAST_TAG=$(git describe --tags --abbrev=0 2>/dev/null || echo "")
if [[ -n "${LAST_TAG}" ]]; then
    SQUASH_BASE="${LAST_TAG}"
    info "Squashing commits since ${LAST_TAG}"
else
    # First release — squash entire history
    SQUASH_BASE=$(git rev-list --max-parents=0 HEAD)
    info "First release — squashing full history"
fi

git checkout -b "${RELEASE_BRANCH}"

# Soft reset to squash base, re-commit everything as one
git reset --soft "${SQUASH_BASE}"
git commit -m "release: ${TAG}

$(git log ${SQUASH_BASE}..HEAD~1 --oneline --no-merges 2>/dev/null || echo 'Initial release')" \
  --allow-empty

success "Squashed into single release commit"

# ── Tag ───────────────────────────────────────────────────────────────────────
git tag -a "${TAG}" -m "Pipeline-IQ Agent ${TAG}"
success "Tagged: ${TAG}"

# ── Push to public remote ─────────────────────────────────────────────────────
info "Pushing to ${PUBLIC_REMOTE}/main..."
git push "${PUBLIC_REMOTE}" "${RELEASE_BRANCH}:main" --force
git push "${PUBLIC_REMOTE}" "${TAG}"
success "Pushed to $(git remote get-url ${PUBLIC_REMOTE})"

# ── Also tag on origin ────────────────────────────────────────────────────────
git push origin "${TAG}"
success "Tag pushed to origin"

# ── Clean up release branch ───────────────────────────────────────────────────
git checkout "${CURRENT_BRANCH}"
git branch -D "${RELEASE_BRANCH}"
success "Release branch cleaned up"

echo ""
echo -e "${GREEN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║   ✅  Released ${TAG} to pipeline-iq/agent   ${NC}"
echo -e "${GREEN}╚══════════════════════════════════════════════╝${NC}"
echo ""
echo -e "  Public repo : ${CYAN}$(git remote get-url ${PUBLIC_REMOTE})${NC}"
echo -e "  Tag         : ${CYAN}${TAG}${NC}"
echo -e "  Install     : ${CYAN}curl -fsSL https://raw.githubusercontent.com/pipeline-iq/agent/main/install.sh | bash${NC}"
echo ""
