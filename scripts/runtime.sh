#!/usr/bin/env bash
# Source before invoking tools so even their first downloads stay local.
_project_storage_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
while IFS='=' read -r _storage_key _storage_relative; do
  [[ -z "$_storage_key" || "$_storage_key" == \#* ]] && continue
  # A Windows checkout may use CRLF even when invoked from Bash.
  _storage_relative=${_storage_relative%$'\r'}
  export "$_storage_key=$_project_storage_root/$_storage_relative"
done < "$_project_storage_root/app/runtime-paths.env"
mkdir -p "$TMPDIR"
export UV_MANAGED_PYTHON=true
export UV_PYTHON_INSTALL_REGISTRY=false
unset _project_storage_root _storage_key _storage_relative
