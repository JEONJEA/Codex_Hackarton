#!/usr/bin/env bash
set -Eeuo pipefail
image=${1:?Usage: deploy-on-ec2.sh ECR_IMAGE_DIGEST_URI}
[[ $EUID == 0 ]] || { echo 'Run through SSM as root'; exit 1; }
exec 9>/run/appliance-mongodb-deploy.lock
flock -n 9 || { echo 'Another deployment is running'; exit 1; }
for _ in $(seq 1 120); do
  [[ -f /opt/appliance-mongodb/bootstrap-ready ]] && break
  sleep 5
done
[[ -f /opt/appliance-mongodb/bootstrap-ready ]] || { echo 'EC2 bootstrap incomplete; inspect cloud-init-output.log'; exit 1; }
source /etc/appliance-mongodb.conf
[[ "$image" =~ ^${ECR_REPOSITORY_URL//./\.}@sha256:[a-f0-9]{64}$ ]] || { echo 'Unexpected repository or image digest'; exit 1; }
mountpoint -q /srv/mongodb || { echo 'EBS is not mounted; refusing to use root disk'; exit 1; }
registry=${ECR_REPOSITORY_URL%%/*}
aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$registry"
docker pull "$image"
docker logout "$registry" >/dev/null

# Keep each container's credentials immutable. The parent directory is root-only
# on the host; files inside the read-only container mount must be readable by mongod.
umask 077
mkdir -p /opt/appliance-mongodb/private
chmod 700 /opt/appliance-mongodb/private
runtime=$(mktemp -d /opt/appliance-mongodb/private/release-XXXXXX)
aws secretsmanager get-secret-value --secret-id "$SECRET_ARN" --region "$AWS_REGION" \
  --query SecretString --output text > "$runtime/secret.json"
python3 - "$runtime" <<'PY'
import json, pathlib, re, sys
root = pathlib.Path(sys.argv[1])
secret = json.loads((root / 'secret.json').read_text())
names = ('root_username', 'root_password', 'app_username', 'app_password', 'database')
for name in names:
    value = secret.get(name)
    if not isinstance(value, str) or not value or value != value.strip() or '\n' in value or '\r' in value:
        raise SystemExit('Invalid secret field: ' + name)
if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,62}', secret['database']):
    raise SystemExit('Invalid database name')
for name in names:
    path = root / name
    path.write_text(secret[name])
    path.chmod(0o444)
(root / 'secret.json').unlink()
root.chmod(0o755)
PY
database=$(cat "$runtime/database")

# Check the app credentials against the current server before disrupting it.
# Changing a Secrets Manager value alone cannot rotate an existing DB user.
if docker inspect appliance-mongodb >/dev/null 2>&1; then
  if [[ $(docker inspect --format '{{.State.Running}}' appliance-mongodb) != true ]]; then
    echo 'Current container is stopped. Recover it before another deployment.'; exit 1
  fi
  docker run --rm --network container:appliance-mongodb \
    -v "$runtime:/run/secrets/mongodb:ro" \
    -e MONGO_INITDB_ROOT_USERNAME_FILE=/run/secrets/mongodb/root_username \
    -e MONGO_INITDB_ROOT_PASSWORD_FILE=/run/secrets/mongodb/root_password \
    --entrypoint mongosh "$image" --quiet --norc --file /opt/mongodb/healthcheck.js
  docker run --rm --network container:appliance-mongodb \
    -v "$runtime:/run/secrets/mongodb:ro" -e MONGO_INITDB_DATABASE="$database" \
    --entrypoint mongosh "$image" --quiet --norc --eval '
      const fs = require("fs");
      const d = db.getSiblingDB(process.env.MONGO_INITDB_DATABASE);
      if (!d.auth(fs.readFileSync("/run/secrets/mongodb/app_username", "utf8"),
                  fs.readFileSync("/run/secrets/mongodb/app_password", "utf8"))) {
        throw new Error("App credentials differ from existing MongoDB users");
      }
      d.getCollection("conversations").findOne({});
    '
  docker rm appliance-mongodb-previous >/dev/null 2>&1 || true
  docker stop --time 60 appliance-mongodb >/dev/null
  docker rename appliance-mongodb appliance-mongodb-previous
fi
docker run -d --name appliance-mongodb --restart unless-stopped \
  -p 127.0.0.1:27017:27017 --stop-timeout 60 \
  -v /srv/mongodb/data:/data/db -v /srv/mongodb/config:/data/configdb \
  -v "$runtime:/run/secrets/mongodb:ro" \
  -e MONGO_INITDB_ROOT_USERNAME_FILE=/run/secrets/mongodb/root_username \
  -e MONGO_INITDB_ROOT_PASSWORD_FILE=/run/secrets/mongodb/root_password \
  -e MONGODB_APP_USERNAME_FILE=/run/secrets/mongodb/app_username \
  -e MONGODB_APP_PASSWORD_FILE=/run/secrets/mongodb/app_password \
  -e MONGO_INITDB_DATABASE="$database" "$image" >/dev/null
healthy=false
for _ in $(seq 1 120); do
  status=$(docker inspect --format '{{.State.Health.Status}}' appliance-mongodb)
  if [[ "$status" == healthy ]]; then healthy=true; break; fi
  if [[ "$status" == unhealthy ]]; then break; fi
  sleep 2
done
if [[ "$healthy" != true ]]; then
  echo 'MongoDB health check failed. Data and the previous container are retained.'
  echo 'Inspect docker logs appliance-mongodb. Do not downgrade without checking MongoDB compatibility.'
  exit 1
fi
docker exec appliance-mongodb mongosh --quiet --norc --eval '
  const fs = require("fs");
  const d = db.getSiblingDB(process.env.MONGO_INITDB_DATABASE);
  if (!d.auth(fs.readFileSync(process.env.MONGODB_APP_USERNAME_FILE, "utf8"),
              fs.readFileSync(process.env.MONGODB_APP_PASSWORD_FILE, "utf8"))) throw new Error("App auth failed");
  d.getCollection("conversations").findOne({});
'
printf '%s\n' "$image" > /opt/appliance-mongodb/deployed-image
echo 'MongoDB deployment and app authentication succeeded.'
