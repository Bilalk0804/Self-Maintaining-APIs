#!/usr/bin/env bash
# Apply the Radius migrations in the same order as CI. Each file is safe to run again.
set -euo pipefail

files=(
  001JobQueue.sql
  002NormalizeJobQueue.sql
  003ProviderCatalog.sql
  003ProviderPayloads.sql
  004SourceIndex.sql
)

for file in "${files[@]}"; do
  echo "applying ${file}"
  psql --set ON_ERROR_STOP=1 --file "/migrations/${file}"
done
