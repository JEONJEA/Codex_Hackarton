#!/usr/bin/env bash
set -Eeuo pipefail
image=${1:?Usage: smoke-test.sh IMAGE}
name="mongo-smoke-${RANDOM}-$$"
volume="${name}-data"
secret_volume="${name}-secrets"
cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
  docker volume rm "$secret_volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT
# Exercise the same read-only credential files used on EC2, including readability
# after the official entrypoint drops from root to the mongodb user.
docker run --rm -v "$secret_volume:/run/secrets/mongodb" --entrypoint bash "$image" -c '
  printf %s test_admin > /run/secrets/mongodb/root_username
  printf %s test-root-only > /run/secrets/mongodb/root_password
  printf %s test_app > /run/secrets/mongodb/app_username
  printf %s test-app-only > /run/secrets/mongodb/app_password
  chmod 755 /run/secrets/mongodb
  chmod 444 /run/secrets/mongodb/*
'
start() {
  docker run -d --name "$name" -v "$volume:/data/db" \
    -v "$secret_volume:/run/secrets/mongodb:ro" \
    -e MONGO_INITDB_ROOT_USERNAME_FILE=/run/secrets/mongodb/root_username \
    -e MONGO_INITDB_ROOT_PASSWORD_FILE=/run/secrets/mongodb/root_password \
    -e MONGO_INITDB_DATABASE=appliance_agent \
    -e MONGODB_APP_USERNAME_FILE=/run/secrets/mongodb/app_username \
    -e MONGODB_APP_PASSWORD_FILE=/run/secrets/mongodb/app_password "$image" >/dev/null
  for _ in $(seq 1 90); do
    status=$(docker inspect --format '{{.State.Health.Status}}' "$name")
    if [[ "$status" == healthy ]]; then return; fi
    if [[ "$status" == unhealthy ]]; then break; fi
    sleep 2
  done
  docker logs "$name"
  return 1
}
start
docker exec "$name" mongosh --quiet --norc --eval '
  const d = db.getSiblingDB("appliance_agent");
  if (!d.auth("test_app", "test-app-only")) throw new Error("app auth failed");
  d.smoke.insertOne({_id: "persistent", value: 42});
  if (d.smoke.findOne({_id: "persistent"}).value !== 42) throw new Error("read failed");
  try {
    db.getSiblingDB("admin").runCommand({usersInfo: 1});
    throw new Error("app can access admin");
  } catch (error) { if (error.code !== 13) throw error; }
'
docker exec "$name" mongosh --quiet --norc --eval '
  try {
    db.getSiblingDB("appliance_agent").runCommand({find: "smoke"});
    throw new Error("unauthenticated access allowed");
  } catch (error) { if (error.code !== 13) throw error; }
'
docker stop --time 60 "$name" >/dev/null
docker rm "$name" >/dev/null
start
docker exec "$name" mongosh --quiet --norc --eval '
  const d = db.getSiblingDB("appliance_agent");
  if (!d.auth("test_app", "test-app-only")) throw new Error("app auth failed after restart");
  if (d.smoke.findOne({_id: "persistent"}).value !== 42) throw new Error("data lost");
'
echo 'MongoDB authentication, permissions, and persistence passed.'
