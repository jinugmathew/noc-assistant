# AWS SNS (placeholder for later)

This folder is intentionally a placeholder. **The project does not create, modify
or delete any AWS resources.** The noc-api already accepts SNS-formatted POSTs,
so you can wire a real SNS topic later if you want.

## What is already implemented

`POST /webhook/sns` handles:

| SNS `Type` | Behaviour |
|---|---|
| `SubscriptionConfirmation` | Requires a valid `?token=` and `TopicArn`. Returns `confirmation_pending` unless `SNS_AUTO_CONFIRM=true`. |
| `Notification` | Parses CloudWatch alarm JSON (or plain text) into an incident. |
| `UnsubscribeConfirmation` | Logged and ignored. |

Every request must include `?token=<SNS_WEBHOOK_TOKEN>` and a `TopicArn` that
exactly matches `SNS_TOPIC_ARN`, otherwise noc-api returns 403. Both values are
empty by default, which rejects all SNS requests until you set them in `.env`.

`SNS_AUTO_CONFIRM` defaults to **false** on purpose: confirming a subscription is
an action on a cloud resource. Turn it on only when you are deliberately testing
with your own AWS account. When enabled, noc-api only fetches an HTTPS
`SubscribeURL` whose host ends with `.amazonaws.com`.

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
- severity: `P1` for `ALARM`
- resolved when `NewStateValue` is `OK`

You can test with the included script:

```powershell
python tests/test_webhook.py
```

It includes a subscription-confirmation test and an alarm firing/OK test, and
never calls AWS. Set `SNS_WEBHOOK_TOKEN` and `SNS_TOPIC_ARN` in your shell to
match `.env` if you changed the defaults.

## If you later connect real AWS SNS

1. Your local endpoint is not reachable from the internet. Use a tunnel
   (Cloudflare Tunnel, ngrok, ...) or deploy noc-api behind HTTPS.
2. Set `SNS_WEBHOOK_TOKEN` and `SNS_TOPIC_ARN` in `.env`, then subscribe the
   topic to `https://your-host/webhook/sns?token=<SNS_WEBHOOK_TOKEN>`.
3. Create the topic and subscription in the AWS console (outside this project).
4. Confirm the subscription manually, or set `SNS_AUTO_CONFIRM=true` for a
   controlled test.
5. **Before production:** verify the SNS message signature, keep the token and
   full webhook URL out of logs/screenshots, add rate limiting, and store
   secrets outside the repo.
6. Add an SNS topic policy that only allows the intended CloudWatch alarms to
   publish.

## Lambda auto-reboot (Stage 3)

`lambda_auto_reboot.py` is a minimal SNS subscriber that reboots a single EC2
instance when a CloudWatch alarm enters `ALARM`. It ignores `OK` and other
states.

- Source: [`lambda_auto_reboot.py`](lambda_auto_reboot.py)
- Trigger: SNS topic subscription (same topic used for noc-api).
- Env vars: `INSTANCE_ID` (required), `WAIT_SECONDS` (default `20`).
- Behavior: on `ALARM`, wait 20 seconds, then call `ec2:RebootInstances` for the
  configured instance only.

Minimal IAM policy (allow reboot on **one** instance only; replace region,
account, and instance ID):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "AllowRebootSingleInstance",
      "Effect": "Allow",
      "Action": "ec2:RebootInstances",
      "Resource": "arn:aws:ec2:us-east-1:123456789012:instance/i-0123456789abcdef0"
    }
  ]
}
```

Also attach the AWS-managed `AWSLambdaBasicExecutionRole` policy for CloudWatch
Logs. Do not grant broader EC2 permissions.

## Not included

- AWS CLI commands or Terraform/CloudFormation.
- SNS signature verification code.
- Cost estimates.

Keep this folder as documentation until you are ready to do that work
deliberately.
