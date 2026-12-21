output "front_url" {
  value = "https://${aws_cloudfront_distribution.front.domain_name}"
}

output "front_bucket" {
  value = aws_s3_bucket.front.bucket
}

output "front_distribution_id" {
  description = "Para invalidar el caché después de publicar el front."
  value       = aws_cloudfront_distribution.front.id
}

output "api_url" {
  value = trimsuffix(aws_lambda_function_url.api.function_url, "/")
}

output "nightly_state_machine" {
  description = "Para correr el pipeline nocturno a mano: aws stepfunctions start-execution --state-machine-arn <esto>"
  value       = aws_sfn_state_machine.nightly.arn
}
