data "aws_caller_identity" "current" {}
data "aws_availability_zones" "available" { state = "available" }
data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_vpc" "mongo" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
}
resource "aws_subnet" "mongo" {
  vpc_id            = aws_vpc.mongo.id
  cidr_block        = "10.42.1.0/24"
  availability_zone = data.aws_availability_zones.available.names[0]
}
resource "aws_internet_gateway" "mongo" { vpc_id = aws_vpc.mongo.id }
resource "aws_route_table" "mongo" {
  vpc_id = aws_vpc.mongo.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.mongo.id
  }
}
resource "aws_route_table_association" "mongo" {
  subnet_id      = aws_subnet.mongo.id
  route_table_id = aws_route_table.mongo.id
}
resource "aws_security_group" "mongo" {
  name        = var.project_name
  description = "No inbound ports. Access MongoDB through SSM port forwarding."
  vpc_id      = aws_vpc.mongo.id
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_vpc_security_group_ingress_rule" "mongodb_api" {
  count             = var.mongodb_client_cidr == null ? 0 : 1
  security_group_id = aws_security_group.mongo.id
  description       = "MongoDB from the trusted API egress address"
  cidr_ipv4         = var.mongodb_client_cidr
  from_port         = 27017
  ip_protocol       = "tcp"
  to_port           = 27017
}
resource "aws_ecr_repository" "mongo" {
  name                 = var.project_name
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
  encryption_configuration { encryption_type = "AES256" }
}

resource "aws_ecr_repository" "api" {
  name                 = "appliance-api"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration { scan_on_push = true }
  encryption_configuration { encryption_type = "AES256" }
}

# The API key is synced from the GitHub Actions secret during deployment.
resource "aws_secretsmanager_secret" "api_runtime" {
  name                    = "appliance-api/runtime"
  recovery_window_in_days = 7
}

# Create only the secret container; put the value with create-secret.py so that
# passwords never appear in Terraform state or GitHub Actions.
resource "aws_secretsmanager_secret" "mongo" {
  name                    = "${var.project_name}/credentials"
  recovery_window_in_days = 7
}

resource "aws_iam_role" "instance" {
  name = "${var.project_name}-instance"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}
resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}
resource "aws_iam_role_policy" "instance" {
  role = aws_iam_role.instance.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
      { Effect = "Allow", Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"], Resource = [aws_ecr_repository.mongo.arn, aws_ecr_repository.api.arn] },
      { Effect = "Allow", Action = ["secretsmanager:GetSecretValue"], Resource = [aws_secretsmanager_secret.mongo.arn, aws_secretsmanager_secret.api_runtime.arn] }
    ]
  })
}
resource "aws_iam_instance_profile" "mongo" {
  name = var.project_name
  role = aws_iam_role.instance.name
}
resource "aws_ebs_volume" "data" {
  availability_zone = aws_subnet.mongo.availability_zone
  size              = var.data_volume_size
  type              = "gp3"
  encrypted         = true
  tags              = { Name = "${var.project_name}-data" }
  lifecycle { prevent_destroy = true }
}
resource "aws_instance" "mongo" {
  ami                         = data.aws_ssm_parameter.ami.value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.mongo.id
  associate_public_ip_address = true
  vpc_security_group_ids      = [aws_security_group.mongo.id]
  iam_instance_profile        = aws_iam_instance_profile.mongo.name
  user_data = templatefile("${path.module}/user-data.sh.tftpl", {
    aws_region = var.aws_region
    secret_arn = aws_secretsmanager_secret.mongo.arn
    repository = aws_ecr_repository.mongo.repository_url
    volume_id  = replace(aws_ebs_volume.data.id, "-", "")
  })
  user_data_replace_on_change = true
  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
  }
  root_block_device {
    volume_size = 16
    volume_type = "gp3"
    encrypted   = true
  }
  tags       = { Name = var.project_name }
  depends_on = [aws_route_table_association.mongo, aws_iam_role_policy_attachment.ssm, aws_iam_role_policy.instance]
}

resource "aws_eip" "mongo" {
  domain   = "vpc"
  instance = aws_instance.mongo.id
  tags     = { Name = "${var.project_name}-public-ip" }
}
resource "aws_volume_attachment" "data" {
  device_name                    = "/dev/sdf"
  volume_id                      = aws_ebs_volume.data.id
  instance_id                    = aws_instance.mongo.id
  stop_instance_before_detaching = true
}

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.github_oidc_provider_arn == null ? 1 : 0
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}
locals {
  oidc_provider_arn = var.github_oidc_provider_arn != null ? var.github_oidc_provider_arn : aws_iam_openid_connect_provider.github[0].arn
  github_owner      = split("/", var.github_repository)[0]
  github_repo_name  = split("/", var.github_repository)[1]
}
resource "aws_iam_role" "github" {
  name = "${var.project_name}-github"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Principal = { Federated = local.oidc_provider_arn }, Action = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
          "token.actions.githubusercontent.com:sub" = "repo:${local.github_owner}@${var.github_owner_id}/${local.github_repo_name}@${var.github_repository_id}:ref:refs/heads/${var.github_branch}"
        }
      }
    }]
  })
}
resource "aws_iam_role_policy" "github" {
  role = aws_iam_role.github.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
      { Effect = "Allow", Action = ["ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:DescribeImages"], Resource = aws_ecr_repository.mongo.arn },
      { Effect = "Allow", Action = ["ecr:BatchCheckLayerAvailability", "ecr:GetDownloadUrlForLayer", "ecr:BatchGetImage", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:DescribeImages"], Resource = aws_ecr_repository.api.arn },
      { Effect = "Allow", Action = ["secretsmanager:PutSecretValue"], Resource = aws_secretsmanager_secret.api_runtime.arn },
      { Effect = "Allow", Action = ["ssm:SendCommand"], Resource = ["arn:aws:ssm:${var.aws_region}::document/AWS-RunShellScript", aws_instance.mongo.arn] },
      { Effect = "Allow", Action = ["ssm:GetCommandInvocation", "ssm:CancelCommand"], Resource = "*" }
    ]
  })
}
