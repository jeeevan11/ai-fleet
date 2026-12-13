#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DEST="${HOME}/bin"
SKILLS_DEST="${HOME}/.gemini/config/skills"

mkdir -p "${BIN_DEST}" "${SKILLS_DEST}"

echo "Installing CLI tools to ${BIN_DEST}..."
for tool in "${REPO_DIR}/bin/"*; do
  name="$(basename "${tool}")"
  ln -sf "${tool}" "${BIN_DEST}/${name}"
  chmod +x "${tool}"
done

echo "Installing skills to ${SKILLS_DEST}..."
for skill_dir in "${REPO_DIR}/skills/"*; do
  name="$(basename "${skill_dir}")"
  mkdir -p "${SKILLS_DEST}/${name}"
  cp -f "${skill_dir}/SKILL.md" "${SKILLS_DEST}/${name}/SKILL.md"
done

echo ""
echo "Done! Make sure ${BIN_DEST} is in your PATH:"
echo "  export PATH=\"\$HOME/bin:\$PATH\""
echo ""
echo "Optional: copy templates/GEMINI.md.example or templates/CLAUDE.md.example"
echo "and .env.example to configure your environment."
