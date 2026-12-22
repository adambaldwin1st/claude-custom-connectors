output "base_url" {
  value = aws_lambda_function_url.this.function_url
}

output "connector_urls" {
  description = "Paste each URL into claude.ai as a separate custom connector."
  value = {
    github = "${trimsuffix(aws_lambda_function_url.this.function_url, "/")}/github"
  }
}

output "secret_parameters" {
  description = "Fill these in once with aws ssm put-parameter --overwrite (README step 4)."
  value       = [for p in aws_ssm_parameter.secret : p.name]
}
