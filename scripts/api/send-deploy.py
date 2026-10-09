"""Send the API deployment script to the existing EC2 through SSM and wait for completion."""
import argparse
import base64
import json
from pathlib import Path
import re
import subprocess
import time


def aws(*args):
    result = subprocess.run(["aws", *args, "--output", "json"], text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--secret-arn", required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"\d{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/appliance-api@sha256:[a-f0-9]{64}", args.image):
        raise SystemExit("Expected an immutable appliance-api ECR digest URI")
    if not re.fullmatch(r"arn:aws:secretsmanager:[a-z0-9-]+:\d{12}:secret:[A-Za-z0-9/_+=.@-]+", args.secret_arn):
        raise SystemExit("Expected an AWS Secrets Manager ARN")
    script = Path(__file__).with_name("deploy-on-ec2.sh").read_bytes()
    encoded = base64.b64encode(script).decode("ascii")
    command = (
        "set -eu\n"
        "install -d -m 700 /opt/appliance-api/pipeline\n"
        f"printf '%s' '{encoded}' | base64 -d > /opt/appliance-api/pipeline/deploy.sh\n"
        f"bash /opt/appliance-api/pipeline/deploy.sh '{args.image}' '{args.secret_arn}'"
    )
    response = aws(
        "ssm", "send-command", "--instance-ids", args.instance_id,
        "--document-name", "AWS-RunShellScript",
        "--parameters", json.dumps({"commands": [command], "executionTimeout": ["1800"]}),
        "--timeout-seconds", "600",
    )
    command_id = response["Command"]["CommandId"]
    print("SSM command:", command_id)
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        try:
            result = aws("ssm", "get-command-invocation", "--command-id", command_id,
                         "--instance-id", args.instance_id)
        except RuntimeError as error:
            if "InvocationDoesNotExist" in str(error):
                time.sleep(5)
                continue
            raise
        if result["Status"] not in {"Pending", "InProgress", "Delayed", "Cancelling"}:
            print(result.get("StandardOutputContent", ""))
            print(result.get("StandardErrorContent", ""))
            if result["Status"] != "Success" or result.get("ResponseCode") != 0:
                raise SystemExit(f"SSM deployment failed: {result['Status']}")
            break
        time.sleep(10)
    else:
        aws("ssm", "cancel-command", "--command-id", command_id,
            "--instance-ids", args.instance_id)
        raise SystemExit("SSM deployment timed out")


if __name__ == "__main__":
    main()
