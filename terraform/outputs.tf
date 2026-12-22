locals {
  base_url = "https://${aws_api_gateway_rest_api.this.id}.execute-api.${var.region}.amazonaws.com/${aws_api_gateway_stage.prod.stage_name}"
}

output "base_url" {
  value = local.base_url
}

output "connector_urls" {
  description = "Paste each URL into claude.ai as a separate custom connector."
  value = {
    github  = "${local.base_url}/github"
    discord = "${local.base_url}/discord"
  }
}

output "secret_parameters" {
  description = "Fill these in once with aws ssm put-parameter --overwrite (README step 4)."
  value       = [for p in aws_ssm_parameter.secret : p.name]
}
