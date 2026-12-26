output "webhook_url" {
  description = "Paste into GitHub: Settings > Webhooks > Payload URL."
  value       = "${aws_apigatewayv2_api.http.api_endpoint}/webhook"
}
