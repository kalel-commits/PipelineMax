# Deploying PipelineAI on AWS

```
GitHub -> API Gateway -> receiver Lambda -> SQS -> worker Lambda -> GitHub status + comment
                         (checks signature)  |      (scans the diff) <-> DynamoDB (history)
                                             +-> dead-letter queue -> alarm email
```

Needs the AWS CLI (signed in), Terraform 1.6+ and Python. Commands are for PowerShell.

## 1. Store the two secrets

They go straight into SSM Parameter Store, so they are never in git or Terraform state.
The GitHub token is fine-grained, limited to the repos you want checked, with
**Commit statuses: write** and **Pull requests: write**.

```powershell
$webhook = python -c "import secrets; print(secrets.token_hex(32))"
aws ssm put-parameter --region us-east-1 --type SecureString --name /pipelineai/webhook-secret --value $webhook
$webhook | Set-Clipboard   # for step 3

$token = [Net.NetworkCredential]::new("", (Read-Host "GitHub token" -AsSecureString)).Password
aws ssm put-parameter --region us-east-1 --type SecureString --name /pipelineai/github-token --value $token
```

## 2. Deploy

```powershell
cd infra
python build_lambda.py
terraform init
terraform apply -var "alert_email=you@example.com"
```

Confirm the subscription email from AWS, or alarms will not reach you.

## 3. Connect GitHub

Repo > Settings > Webhooks > Add webhook:

- Payload URL: the `webhook_url` output
- Content type: `application/json`
- Secret: the webhook secret from step 1
- Events: **Pull requests** only

To actually stop merges, require the `PipelineAI / Guardrail` status in a branch protection rule.

## Operating it

- Logs: `aws logs tail /aws/lambda/pipelineai-worker --region us-east-1 --follow`
- New code: rerun `python build_lambda.py`, then `terraform apply`
- After changing a secret, redeploy or wait for new Lambda instances: values are cached
- AI-written fixes are not part of the AWS build; comments use each rule's own advice
- Remove everything: `terraform destroy`, then delete the two SSM parameters
