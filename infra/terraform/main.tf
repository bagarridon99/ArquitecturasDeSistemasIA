# Infraestructura mínima del EFT (ITY1102) en AWS: 1 EC2 con Docker Compose, S3, SSM, roles IAM y OIDC de GitHub.
# Región us-east-2: la política de la organización (SCP) bloquea EC2/SageMaker en las demás regiones probadas.
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}

variable "region" {
  default = "us-east-2"
}

variable "github_repo" {
  default = "bagarridon99/ArquitecturasDeSistemasIA"
}

variable "github_repo_immutable" {
  # Prefijo del claim sub: gh api repos/<repo>/actions/oidc/customization/sub
  default = "bagarridon99@169115281/ArquitecturasDeSistemasIA@1470268537"
}

variable "instance_type" {
  # Free Plan: solo se pueden lanzar tipos elegibles para el free tier (2 vCPU, 8 GB, x86).
  # Con una cuenta de pago basta cambiarlo a c5.xlarge.
  default = "m7i-flex.large"
}

provider "aws" {
  region  = var.region
  profile = "escudo"
  # Salvaguarda: este código solo puede aplicarse en la cuenta del EFT (nunca en la de Copec).
  allowed_account_ids = ["913543474251"]
  default_tags {
    tags = { Project = "escudo-digital", Env = "eft" }
  }
}

data "aws_caller_identity" "me" {}

locals {
  account_id = data.aws_caller_identity.me.account_id
  bucket     = "escudo-digital-${local.account_id}"
}

# ------------------------------------------------------------------ red (VPC por defecto)
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
  filter {
    name   = "default-for-az"
    values = ["true"]
  }
}

# Solo 80 y 443 hacia Internet. Sin SSH (puerto 22): se entra por Session Manager.
resource "aws_security_group" "ec2" {
  name        = "escudo-ec2"
  description = "Escudo Digital: solo HTTP/HTTPS"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "HTTP (redirige a HTTPS en el gateway)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ------------------------------------------------------------------ S3 (dataset y modelos)
resource "aws_s3_bucket" "data" {
  bucket        = local.bucket
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "data" {
  bucket                  = aws_s3_bucket.data.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "data" {
  bucket = aws_s3_bucket.data.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_policy" "tls_only" {
  bucket = aws_s3_bucket.data.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.data]
}

# ------------------------------------------------------------------ secretos en SSM Parameter Store
locals {
  secret_names = [
    "postgres_password", "app_db_password", "ro_db_password", "rabbitmq_pass",
    "grafana_admin_password", "api_key_core", "api_key_analyst", "api_key_supervisor",
  ]
}

resource "random_password" "secret" {
  for_each = toset(local.secret_names)
  length   = 24
  special  = false
}

resource "aws_ssm_parameter" "secret" {
  for_each = toset(local.secret_names)
  name     = "/escudo/${each.key}"
  type     = "SecureString"
  value    = random_password.secret[each.key].result
}

# ------------------------------------------------------------------ rol de la instancia EC2
resource "aws_iam_role" "ec2" {
  name = "escudo-ec2"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "ec2.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.ec2.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "ec2_app" {
  name = "escudo-ec2-app"
  role = aws_iam_role.ec2.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["ssm:GetParameter", "ssm:GetParameters"]
        Resource = "arn:aws:ssm:${var.region}:${local.account_id}:parameter/escudo/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:ListBucket"]
        Resource = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]
      },
    ]
  })
}

resource "aws_iam_instance_profile" "ec2" {
  name = "escudo-ec2"
  role = aws_iam_role.ec2.name
}

# ------------------------------------------------------------------ EC2 + IP elástica
data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "aws_instance" "app" {
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnets.default.ids[0]
  vpc_security_group_ids = [aws_security_group.ec2.id]
  iam_instance_profile   = aws_iam_instance_profile.ec2.name
  user_data              = file("${path.module}/../ec2/user_data.sh")

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required" # IMDSv2 obligatorio
  }
  root_block_device {
    volume_type = "gp3"
    volume_size = 30
    encrypted   = true
  }
  tags = { Name = "escudo-digital" }
}

resource "aws_eip" "app" {
  instance = aws_instance.app.id
  domain   = "vpc"
}

# ------------------------------------------------------------------ OIDC de GitHub Actions (sin llaves estáticas)
resource "aws_iam_openid_connect_provider" "github" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"]
}

resource "aws_iam_role" "github" {
  name = "escudo-github-deploy"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = aws_iam_openid_connect_provider.github.arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "token.actions.githubusercontent.com:aud" = "sts.amazonaws.com"
        }
        # Solo este repositorio y la rama main. GitHub emite el sub con el id inmutable del repo
        # (use_immutable_subject); se acepta también el formato clásico por nombre.
        StringLike = {
          "token.actions.githubusercontent.com:sub" = [
            "repo:${var.github_repo}:ref:refs/heads/main",
            "repo:${var.github_repo_immutable}:ref:refs/heads/main",
          ]
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "github_deploy" {
  name = "escudo-github-deploy"
  role = aws_iam_role.github.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = "ssm:SendCommand"
        Resource = [
          "arn:aws:ec2:${var.region}:${local.account_id}:instance/${aws_instance.app.id}",
          "arn:aws:ssm:${var.region}::document/AWS-RunShellScript",
        ]
      },
      {
        # GetCommandInvocation no admite restringir por recurso.
        Effect   = "Allow"
        Action   = ["ssm:GetCommandInvocation", "ssm:ListCommandInvocations"]
        Resource = "*"
      },
    ]
  })
}

# ------------------------------------------------------------------ rol de ejecución de SageMaker
resource "aws_iam_role" "sagemaker" {
  name = "escudo-sagemaker"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "sagemaker.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
}

resource "aws_iam_role_policy" "sagemaker" {
  name = "escudo-sagemaker"
  role = aws_iam_role.sagemaker.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:ListBucket"]
        Resource = [aws_s3_bucket.data.arn, "${aws_s3_bucket.data.arn}/*"]
      },
      {
        # Las imágenes de los algoritmos de AWS y los registros requieren Resource "*" (ecr:GetAuthorizationToken no admite recurso).
        Effect   = "Allow"
        Action   = ["ecr:GetAuthorizationToken", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability", "logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams", "cloudwatch:PutMetricData"]
        Resource = "*"
      },
    ]
  })
}
