"""Send the checked-in deploy script through SSM and wait for its actual result."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import time


def aws(*args):
    result = subprocess.run(["aws", *args, "--output", "json"], text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return json.loads(result.stdout)


def deployment_command(image, script):
    if not re.fullmatch(r"\d{12}\.dkr\.ecr\.[a-z0-9-]+\.amazonaws\.com/[a-z0-9/_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("Expected an immutable ECR image digest URI")
    encoded = base64.b64encode(script).decode("ascii")
    return (
        "set -eu\n"
        "install -d -m 700 /opt/appliance-mongodb/pipeline\n"
        f"printf '%s' '{encoded}' | base64 -d > /opt/appliance-mongodb/pipeline/deploy.sh\n"
        f"bash /opt/appliance-mongodb/pipeline/deploy.sh '{image}'"
    )


def wait_for_command(command_id, instance_id, timeout=1500):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = aws("ssm", "get-command-invocation", "--command-id", command_id, "--instance-id", instance_id)
        except RuntimeError as error:
            if "InvocationDoesNotExist" not in str(error):
                raise
        else:
            status = result["Status"]
            if status not in {"Pending", "InProgress", "Delayed", "Cancelling"}:
                print(result.get("StandardOutputContent", ""))
                print(result.get("StandardErrorContent", ""))
                if status != "Success" or result.get("ResponseCode") != 0:
                    raise RuntimeError(f"SSM deployment failed: {status}")
                return
        time.sleep(10)
    aws("ssm", "cancel-command", "--command-id", command_id, "--instance-ids", instance_id)
    raise TimeoutError("SSM deployment did not finish within 25 minutes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance-id", default=os.getenv("MONGODB_INSTANCE_ID"), required=not os.getenv("MONGODB_INSTANCE_ID"))
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    script = Path(__file__).with_name("deploy-on-ec2.sh").read_bytes()
    command = deployment_command(args.image, script)
    result = aws("ssm", "send-command", "--instance-ids", args.instance_id,
                 "--document-name", "AWS-RunShellScript", "--timeout-seconds", "600",
                 "--parameters", json.dumps({"commands": [command], "executionTimeout": ["1500"]}))
    command_id = result["Command"]["CommandId"]
    print("SSM command:", command_id)
    wait_for_command(command_id, args.instance_id)


if __name__ == "__main__":
    main()
