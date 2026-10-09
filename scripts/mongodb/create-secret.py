"""Seed the Terraform-created secret once; do not print credentials or store them in state."""
import argparse
import json
import secrets
import subprocess
import tempfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--secret-arn", required=True)
    parser.add_argument("--region", default="ap-northeast-2")
    args = parser.parse_args()
    # Refuse rotation: init scripts do not change users on an existing data volume.
    versions = subprocess.check_output([
        "aws", "secretsmanager", "list-secret-version-ids", "--secret-id", args.secret_arn,
        "--region", args.region, "--output", "json",
    ], text=True)
    if json.loads(versions).get("Versions"):
        raise SystemExit("Secret already has a value. Use MongoDB user-management commands to rotate passwords.")
    value = {
        "root_username": "mongo_admin", "root_password": secrets.token_urlsafe(36),
        "app_username": "appliance_app", "app_password": secrets.token_urlsafe(36),
        "database": "appliance_agent",
    }
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "credentials.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        path.chmod(0o600)
        subprocess.run([
            "aws", "secretsmanager", "put-secret-value", "--secret-id", args.secret_arn,
            "--secret-string", "file://" + str(path), "--region", args.region,
            "--output", "json",
        ], check=True, stdout=subprocess.DEVNULL)
    print("MongoDB secret initialized. No credentials were printed.")


if __name__ == "__main__":
    main()
