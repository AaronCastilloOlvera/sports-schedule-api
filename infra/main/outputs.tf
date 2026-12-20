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
