#!/usr/bin/env bash
# Brand-safety check: fails if a confidential file is tracked by git.
# Run locally with `bash scripts/check_brand_safety.sh`; CI runs it on every push and PR.
#
# Allowed under brands/: only the template and the fictional example brand.
# Never allowed anywhere: .env files (except .env.example) and PDFs (source documents).
set -euo pipefail

tracked=$(git ls-files)
problems=0

report() {  # $1 = heading, $2 = matching files (may be empty)
  if [ -n "$2" ]; then
    echo "::error::$1"
    echo "$2" | sed 's/^/  - /'
    problems=1
  fi
}

report "Private brand files are tracked (only brands/_template/ and brands/example-brand/ may be):" \
  "$(echo "$tracked" | grep -E '^brands/' | grep -vE '^brands/(_template|example-brand)/' || true)"
report ".env files are tracked (secrets live only in a local .env):" \
  "$(echo "$tracked" | grep -E '(^|/)\.env(\..+)?$' | grep -vE '(^|/)\.env\.example$' || true)"
report "PDFs are tracked (confidential source documents stay out of git):" \
  "$(echo "$tracked" | grep -iE '\.pdf$' || true)"

if [ "$problems" -ne 0 ]; then
  echo "Brand-safety check FAILED. Remove the files from git with: git rm --cached <file>"
  exit 1
fi
echo "Brand-safety check passed: $(echo "$tracked" | wc -l | tr -d ' ') tracked files, none confidential."
