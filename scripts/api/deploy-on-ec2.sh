#!/usr/bin/env bash
set -Eeuo pipefail
image=${1:?Usage: deploy-on-ec2.sh ECR_IMAGE_DIGEST_URI API_SECRET_ARN}
api_secret_arn=${2:?Usage: deploy-on-ec2.sh ECR_IMAGE_DIGEST_URI API_SECRET_ARN}
[[ $EUID == 0 ]] || { echo 'Run through SSM as root'; exit 1; }
exec 9>/run/appliance-api-deploy.lock
flock -n 9 || { echo 'Another API deployment is running'; exit 1; }
for _ in $(seq 1 120); do
  [[ -f /opt/appliance-mongodb/bootstrap-ready ]] && break
  sleep 5
done
[[ -f /opt/appliance-mongodb/bootstrap-ready ]] || { echo 'EC2 bootstrap incomplete'; exit 1; }
source /etc/appliance-mongodb.conf
[[ "$image" =~ ^[0-9]{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/appliance-api@sha256:[a-f0-9]{64}$ ]] || { echo 'Unexpected API repository or image digest'; exit 1; }
mountpoint -q /srv/mongodb || { echo 'EBS is not mounted; refusing to use root disk'; exit 1; }
docker inspect appliance-mongodb >/dev/null 2>&1 || { echo 'MongoDB container is not deployed'; exit 1; }
[[ $(docker inspect --format '{{.State.Running}}' appliance-mongodb) == true ]] || { echo 'MongoDB container is not running'; exit 1; }

registry=${ECR_REPOSITORY_URL%%/*}
aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$registry"
docker pull "$image"
docker logout "$registry" >/dev/null

umask 077
runtime_dir=/opt/appliance-api/private
install -d -m 700 "$runtime_dir"
aws secretsmanager get-secret-value --secret-id "$api_secret_arn" --region "$AWS_REGION" \
  --query SecretString --output text > "$runtime_dir/api-secret.json"
aws secretsmanager get-secret-value --secret-id "$SECRET_ARN" --region "$AWS_REGION" \
  --query SecretString --output text > "$runtime_dir/mongo-secret.json"
python3 - "$runtime_dir" <<'PY'
import json, pathlib, sys
from urllib.parse import quote_plus

root = pathlib.Path(sys.argv[1])
api = json.loads((root / "api-secret.json").read_text())
mongo = json.loads((root / "mongo-secret.json").read_text())
key = api.get("OPENAI_API_KEY")
if not isinstance(key, str) or not key or "\n" in key or "\r" in key:
    raise SystemExit("Invalid OPENAI_API_KEY in API secret")
user, password, database = (mongo.get("app_username"), mongo.get("app_password"), mongo.get("database"))
if not all(isinstance(x, str) and x for x in (user, password, database)):
    raise SystemExit("Invalid MongoDB app credentials")
uri = f"mongodb://{quote_plus(user)}:{quote_plus(password)}@127.0.0.1:27017/{database}?authSource={database}&directConnection=true"
model = api.get("OPENAI_MODEL", "gpt-5.4-mini")
if not isinstance(model, str) or not model or "\n" in model or "\r" in model:
    raise SystemExit("Invalid OPENAI_MODEL in API secret")
env = root / "runtime.env"
env.write_text(f"OPENAI_API_KEY={key}\nOPENAI_MODEL={model}\nMONGODB_URI={uri}\nMONGODB_DATABASE={database}\nDATA_DIR=/app/data\nREPORTS_DIR=/app/reports\n")
env.chmod(0o600)
(root / "api-secret.json").unlink()
(root / "mongo-secret.json").unlink()
PY

mkdir -p /srv/mongodb/api-data /srv/mongodb/api-reports
chmod 700 /srv/mongodb/api-data /srv/mongodb/api-reports
docker rm appliance-api-previous >/dev/null 2>&1 || true
if docker inspect appliance-api >/dev/null 2>&1; then
  docker stop --time 30 appliance-api >/dev/null || true
  docker rename appliance-api appliance-api-previous
fi
restore_previous() {
  docker rm -f appliance-api >/dev/null 2>&1 || true
  if docker inspect appliance-api-previous >/dev/null 2>&1; then
    docker rename appliance-api-previous appliance-api
    docker start appliance-api >/dev/null
  fi
}
if ! docker run -d --name appliance-api --restart unless-stopped --network host \
  --env-file "$runtime_dir/runtime.env" \
  -v /srv/mongodb/api-data:/app/data \
  -v /srv/mongodb/api-reports:/app/reports \
  "$image" >/dev/null; then
  echo 'API container failed to start; restoring the previous container'
  restore_previous
  exit 1
fi

healthy=false
for _ in $(seq 1 120); do
  status=$(docker inspect --format '{{.State.Health.Status}}' appliance-api 2>/dev/null || true)
  if [[ "$status" == healthy ]]; then healthy=true; break; fi
  if [[ "$status" == unhealthy ]]; then break; fi
  sleep 5
done
if [[ "$healthy" != true ]]; then
  echo 'API health check failed; inspect docker logs appliance-api'
  restore_previous
  exit 1
fi
docker rm appliance-api-previous >/dev/null 2>&1 || true
printf '%s\n' "$image" > /opt/appliance-api/deployed-image
echo 'Python API deployment succeeded.'
