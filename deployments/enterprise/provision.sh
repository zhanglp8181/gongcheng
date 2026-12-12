#!/usr/bin/env bash
set -euo pipefail

# Provision only names generated for this Plane instance. Never alter an existing
# application's database, bucket, user, or the shared Redis service.
printf '%s\n%s\n%s\n' "$PLANE_DB_NAME" "$PLANE_DB_USER" "$PLANE_DB_PASSWORD" | \
  docker exec -i devdeps-postgres16 sh -eu -c '
    IFS= read -r db
    IFS= read -r role
    IFS= read -r password
    case "$db:$role:$password" in *[!a-zA-Z0-9_:]*) exit 1;; esac
    admin() { psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres "$@"; }
    if ! admin -Atc "SELECT 1 FROM pg_roles WHERE rolname = '\''$role'\''" | grep -qx 1; then
      printf "CREATE ROLE \"%s\" LOGIN PASSWORD '\''%s'\'';\n" "$role" "$password" | admin >/dev/null
    fi
    if ! admin -Atc "SELECT 1 FROM pg_database WHERE datname = '\''$db'\''" | grep -qx 1; then
      printf "CREATE DATABASE \"%s\" OWNER \"%s\";\n" "$db" "$role" | admin >/dev/null
    fi
    owner=$(admin -Atc "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '\''$db'\''")
    if [ "$owner" != "$role" ]; then
      printf "Existing database has a different owner; refusing to use it.\n" >&2
      exit 1
    fi
    PGPASSWORD="$password" psql -X -h 127.0.0.1 -U "$role" -d "$db" -Atc "SELECT 1" >/dev/null
  '

printf '%s\n%s\n%s\n%s\n' "$PLANE_S3_BUCKET" "$PLANE_S3_ACCESS_KEY" "$PLANE_S3_SECRET_KEY" "$PLANE_S3_POLICY" | \
  docker exec -i devdeps-minio sh -eu -c '
    IFS= read -r bucket
    IFS= read -r access
    IFS= read -r secret
    IFS= read -r policy
    case "$bucket:$access:$secret:$policy" in *[!a-zA-Z0-9_:-]*) exit 1;; esac
    temp=$(mktemp -d)
    trap '\''rm -rf "$temp"'\'' EXIT HUP INT TERM
    mc --config-dir "$temp" alias set plane-bootstrap http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
    mc --config-dir "$temp" stat "plane-bootstrap/$bucket" >/dev/null 2>&1 || \
      mc --config-dir "$temp" mb "plane-bootstrap/$bucket" >/dev/null
    cat > "$temp/policy.json" <<EOF
{"Version":"2012-10-17","Statement":[
  {"Effect":"Allow","Action":["s3:ListBucket","s3:GetBucketLocation","s3:ListBucketMultipartUploads"],"Resource":["arn:aws:s3:::$bucket"]},
  {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject","s3:DeleteObject","s3:AbortMultipartUpload","s3:ListMultipartUploadParts"],"Resource":["arn:aws:s3:::$bucket/*"]}
]}
EOF
    if ! mc --config-dir "$temp" admin policy info plane-bootstrap "$policy" >/dev/null 2>&1; then
      mc --config-dir "$temp" admin policy create plane-bootstrap "$policy" "$temp/policy.json" >/dev/null
    fi
    if ! mc --config-dir "$temp" admin user info plane-bootstrap "$access" >/dev/null 2>&1; then
      mc --config-dir "$temp" admin user add plane-bootstrap "$access" "$secret" >/dev/null
    fi
    if ! mc --config-dir "$temp" admin policy attach plane-bootstrap "$policy" --user "$access" >"$temp/attach.log" 2>&1; then
      already_attached=no
      while IFS= read -r line; do
        case "$line" in *"already in effect"*) already_attached=yes;; esac
      done < "$temp/attach.log"
      if [ "$already_attached" != yes ]; then
        cat "$temp/attach.log" >&2
        exit 1
      fi
    fi
  '

printf 'Plane database and object-storage account are ready.\n'
