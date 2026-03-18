import os
import base64
import json
import urllib.request
import aws_encryption_sdk


KMS_KEY_ARN = os.environ["KMS_KEY_ARN"]


def handler(event, context):
    client = aws_encryption_sdk.EncryptionSDKClient(
        commitment_policy=aws_encryption_sdk.CommitmentPolicy.REQUIRE_ENCRYPT_ALLOW_DECRYPT
    )
    master_key_provider = aws_encryption_sdk.StrictAwsKmsMasterKeyProvider(
        key_ids=[KMS_KEY_ARN]
    )
    ciphertext = base64.b64decode(event["request"]["code"])
    plaintext, _ = client.decrypt(source=ciphertext, key_provider=master_key_provider)
    code = plaintext.decode("utf-8")

    email = event["request"]["userAttributes"]["email"]
    trigger = event.get("triggerSource", "")

    def build_email(heading, intro, code_label, footer_note):
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <link href="https://fonts.googleapis.com/css2?family=Lora:wght@600&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
</head>
<body style="margin:0;padding:0;background-color:#f4f8f4;font-family:'Inter',sans-serif;">
  <table width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f8f4;padding:40px 0;">
    <tr>
      <td align="center">
        <table width="560" cellpadding="0" cellspacing="0" style="background-color:#ffffff;border-radius:8px;border:1px solid rgba(43,107,43,0.12);overflow:hidden;">

          <!-- Header -->
          <tr>
            <td style="background-color:#2B6B2B;padding:28px 40px;text-align:center;">
              <span style="font-family:'Lora',Georgia,serif;font-size:22px;font-weight:600;color:#ffffff;letter-spacing:-0.3px;">CanopyHub.ai</span>
            </td>
          </tr>

          <!-- Body -->
          <tr>
            <td style="padding:40px 40px 32px;">
              <h1 style="font-family:'Lora',Georgia,serif;font-size:22px;font-weight:600;color:#1a2e1a;margin:0 0 12px;">{heading}</h1>
              <p style="font-size:15px;color:#4a5568;line-height:1.6;margin:0 0 28px;">{intro}</p>

              <!-- Code box -->
              <table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:28px;">
                <tr>
                  <td style="background-color:#f4f8f4;border:1px solid rgba(43,107,43,0.2);border-radius:8px;padding:20px;text-align:center;">
                    <p style="font-size:12px;font-weight:600;color:#2B6B2B;text-transform:uppercase;letter-spacing:1px;margin:0 0 8px;">{code_label}</p>
                    <p style="font-family:'Courier New',monospace;font-size:32px;font-weight:700;color:#1a2e1a;letter-spacing:6px;margin:0;">{code}</p>
                  </td>
                </tr>
              </table>

              <p style="font-size:13px;color:#718096;line-height:1.6;margin:0;">{footer_note}</p>
            </td>
          </tr>

          <!-- Footer -->
          <tr>
            <td style="background-color:#f4f8f4;padding:20px 40px;border-top:1px solid rgba(43,107,43,0.08);">
              <p style="font-size:12px;color:#a0aec0;margin:0;text-align:center;">
                CanopyHub.ai &mdash; Environmental Law Research Platform<br>
                If you didn't request this email, you can safely ignore it.
              </p>
            </td>
          </tr>

        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""

    if "SignUp" in trigger or "ResendCode" in trigger:
        subject = "Verify your CanopyHub.ai account"
        body = build_email(
            heading="Welcome to CanopyHub.ai",
            intro="Thanks for signing up. Enter the code below to verify your email address and activate your account.",
            code_label="Verification Code",
            footer_note="This code expires in 24 hours."
        )
    elif "ForgotPassword" in trigger:
        subject = "Reset your CanopyHub.ai password"
        body = build_email(
            heading="Password Reset Request",
            intro="We received a request to reset your password. Enter the code below to proceed.",
            code_label="Reset Code",
            footer_note="This code expires in 1 hour. If you didn't request a password reset, you can safely ignore this email."
        )
    elif "UpdateUserAttribute" in trigger:
        subject = "Verify your new email address"
        body = build_email(
            heading="Confirm Your New Email",
            intro="Enter the code below to verify your new email address.",
            code_label="Verification Code",
            footer_note="This code expires in 24 hours."
        )
    else:
        subject = "Your CanopyHub.ai verification code"
        body = build_email(
            heading="Your Verification Code",
            intro="Use the code below to complete your request.",
            code_label="Code",
            footer_note="This code expires shortly."
        )

    payload = json.dumps({
        "from": "noreply@canopyhub.ai",
        "to": email,
        "subject": subject,
        "html": body,
    }).encode()

    req = urllib.request.Request(
        "https://api.resend.com/emails",
        data=payload,
        headers={
            "Authorization": f"Bearer {os.environ['RESEND_API_KEY']}",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (compatible; CanopyHub/1.0)",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            print(f"Resend response: {resp.status} for trigger {trigger} to {email}")
    except urllib.error.HTTPError as e:
        error_body = e.read().decode()
        print(f"Resend error {e.code}: {error_body}")
        raise
