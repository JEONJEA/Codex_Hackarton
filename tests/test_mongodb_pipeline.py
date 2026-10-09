"""Pipeline tests run with the stdlib alone, without app dependencies or AWS credentials."""
import base64
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "mongo_deploy", Path(__file__).resolve().parents[1] / "scripts/mongodb/send-deploy.py"
)
deploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy)


class DeploymentTests(unittest.TestCase):
    def test_payload_preserves_script_and_uses_digest(self):
        script = b"#!/bin/bash\nprintf '%s' '$secret'\n"
        image = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/appliance-mongodb@sha256:" + "a" * 64
        command = deploy.deployment_command(image, script)
        self.assertIn(base64.b64encode(script).decode(), command)
        self.assertTrue(command.endswith("'" + image + "'"))

    def test_rejects_tags_and_shell_injection(self):
        for image in ("mongo:latest", "x'; rm -rf /; #", "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com/mongo:latest"):
            with self.subTest(image=image), self.assertRaises(ValueError):
                deploy.deployment_command(image, b"exit 0")

    @patch.object(deploy.time, "sleep")
    def test_wait_handles_eventual_consistency_and_pending(self, sleep):
        with patch.object(deploy, "aws", side_effect=[
            RuntimeError("InvocationDoesNotExist"), {"Status": "InProgress"},
            {"Status": "Success", "ResponseCode": 0},
        ]) as aws:
            deploy.wait_for_command("command", "instance")
        self.assertEqual(aws.call_count, 3)

    def test_failed_remote_command_fails_pipeline(self):
        with patch.object(deploy, "aws", return_value={"Status": "Failed", "ResponseCode": 1}):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                deploy.wait_for_command("command", "instance")

    def test_timeout_cancels_remote_command(self):
        with patch.object(deploy, "aws") as aws, patch.object(deploy.time, "monotonic", side_effect=[0, 1501]):
            with self.assertRaises(TimeoutError):
                deploy.wait_for_command("command", "instance")
            aws.assert_called_once_with("ssm", "cancel-command", "--command-id", "command", "--instance-ids", "instance")


if __name__ == "__main__":
    unittest.main()
