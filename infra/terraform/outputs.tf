output "instance_id" {
  value = aws_instance.app.id
}

output "public_ip" {
  value = aws_eip.app.public_ip
}

output "bucket" {
  value = aws_s3_bucket.data.bucket
}

output "github_role_arn" {
  value = aws_iam_role.github.arn
}

output "sagemaker_role_arn" {
  value = aws_iam_role.sagemaker.arn
}
