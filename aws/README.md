# AWS SNS (placeholder for later)

This folder is intentionally a placeholder. **The project does not create, modify
or delete any AWS resources.** The noc-api already accepts SNS-formatted POSTs,
so you can wire a real SNS topic later if you want.

## What is already implemented

`POST /webhook/sns` handles:

| SNS `Type` | Behaviour |
|---|---|
| `SubscriptionConfirmation` | Logged. Returns `confirmation_pending` unless `SNS_AUTO_CONFIRM=true`. |
| `Notification` | Parses CloudWatch alarm JSON (or plain text) into an incident. |
| `UnsubscribeConfirmation` | Logged and ignored. |

`SNS_AUTO_CONFIRM` defaults to **false** on purpose: confirming a subscription is
an action on a cloud resource. Turn it on only when you are deliberately testing
with your own AWS account.

## Example CloudWatch alarm notification

SNS wraps the alarm JSON in the `Message` string:

```json
{
  "Type": "Notification",
  "MessageId": "11111111-2222-3333-4444-555555555555",
  "TopicArn": "arn:aws:sns:us-east-1:123456789012:noc-alerts",
  "Subject": "ALARM: \"HighCPU-Prod\" in US East (N. Virginia)",
  "Timestamp": "2026-01-01T10:05:00.000Z",
  "Message": "{\"AlarmName\":\"HighCPU-Prod\",\"NewStateValue\":\"ALARM\",\"NewStateReason\":\"Threshold Crossed: 1 datapoint [91.2] was greater than 80.0.\",\"StateChangeTime\":\"2026-01-01T10:00:00.000Z\",\"Trigger\":{\"MetricName\":\"CPUUtilization\",\"Dimensions\":[{\"name\":\"InstanceId\",\"value\":\"i-0123456789abcdef0\"}]}}"
}
```

noc-api maps this to:

- alert name: `HighCPU-Prod`
- host: `i-0123456789abcdef0`
- severity: `P1` (the name contains `Critical`/`Down`) or `P2` by default
- resolved when `NewStateValue` is `OK`

You can test with the included script:

```powershell
python tests/test_webhook.py
```

It includes a subscription-confirmation test and an alarm firing/OK test, and
never calls AWS.

## If you later connect real AWS SNS

1. Your local endpoint is not reachable from the internet. Use a tunnel
   (Cloudflare Tunnel, ngrok, ...) or deploy noc-api behind HTTPS.
2. Create the topic and subscription in the AWS console (outside this project).
3. Confirm the subscription manually, or set `SNS_AUTO_CONFIRM=true` for a
   controlled test.
4. **Before production:** verify the SNS message signature, check the topic ARN
   allow-list, add authentication/rate limiting, and store secrets outside the
   repo.
5. Add an SNS topic policy that only allows the intended CloudWatch alarms to
   publish.

## Not included

- AWS CLI commands or Terraform/CloudFormation.
- IAM policies.
- SNS signature verification code.
- Cost estimates.

Keep this folder as documentation until you are ready to do that work
deliberately.
