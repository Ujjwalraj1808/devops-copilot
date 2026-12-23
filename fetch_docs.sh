#!/usr/bin/env bash
# Sparse-clone only the needed doc folders into docs_source/.
# AWS docs are added manually to docs_source/aws/ (with docs_source/aws/urls.json).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
DEST="$ROOT/docs_source"
TMP="$ROOT/.fetch_tmp"
rm -rf "$TMP"
mkdir -p "$TMP"
trap 'rm -rf "$TMP"' EXIT

sparse_clone() { # repo target_dir dir...
  local repo=$1 dir=$2
  shift 2
  git clone --quiet --depth 1 --filter=blob:none --no-checkout "https://github.com/$repo.git" "$dir"
  git -C "$dir" sparse-checkout set --cone "$@"
  git -C "$dir" checkout --quiet
  for d in "$@"; do
    [ -d "$dir/$d" ] || { echo "ERROR: $repo has no folder '$d' after checkout" >&2; exit 1; }
  done
}

mkdir -p "$DEST"

# data/ holds the text behind `{% data variables.* %}` / `{% data reusables.* %}` tags.
sparse_clone github/docs "$TMP/github" content/actions data/variables data/reusables
rm -rf "$DEST/github_actions" "$DEST/_github_data"
cp -r "$TMP/github/content/actions" "$DEST/github_actions"
mkdir -p "$DEST/_github_data"
cp -r "$TMP/github/data/variables" "$TMP/github/data/reusables" "$DEST/_github_data/"

# The Dockerfile reference is vendored from moby/buildkit; docker/docs mounts it at
# content/reference/dockerfile.md (see hugo.yaml), served at /reference/dockerfile/.
DOCKERFILE_DIR=_vendor/github.com/moby/buildkit/frontend/dockerfile/docs
sparse_clone docker/docs "$TMP/docker" \
  content/manuals/build \
  content/manuals/engine \
  content/manuals/compose \
  content/includes \
  "$DOCKERFILE_DIR"
rm -rf "$DEST/docker" "$DEST/_docker_includes"
mkdir -p "$DEST/docker/reference"
cp -r "$TMP/docker/content/includes" "$DEST/_docker_includes"  # for {{% include "x.md" %}}
cp -r "$TMP/docker/content/manuals" "$DEST/docker/manuals"
find "$DEST/docker/manuals" -maxdepth 1 -type f -delete  # cone mode also pulls parent-level pages
cp "$TMP/docker/$DOCKERFILE_DIR/reference.md" "$DEST/docker/reference/dockerfile.md"

# Which version of each repository was fetched; stored with the index and in the published bundle.
cat > "$DEST/_sources.json" <<EOF
{
  "github/docs": "$(git -C "$TMP/github" rev-parse HEAD)",
  "docker/docs": "$(git -C "$TMP/docker" rev-parse HEAD)"
}
EOF

echo "Markdown files per source:"
for s in github_actions docker; do
  echo "  $s: $(find "$DEST/$s" -name '*.md' | wc -l)"
done
