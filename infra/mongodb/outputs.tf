output "github_variables" {
  description = "Set these as GitHub repository Actions Variables."
  value = {
    AWS_REGION          = var.aws_region
    AWS_ROLE_ARN        = aws_iam_role.github.arn
    ECR_REPOSITORY_URL  = aws_ecr_repository.mongo.repository_url
    MONGODB_INSTANCE_ID = aws_instance.mongo.id
  }
}
output "secret_arn" { value = aws_secretsmanager_secret.mongo.arn }
output "instance_id" { value = aws_instance.mongo.id }
output "mongodb_public_ip" { value = aws_eip.mongo.public_ip }
output "data_volume_id" { value = aws_ebs_volume.data.id }
output "aws_region" { value = var.aws_region }
