# IONOS Email Configuration Guide

Complete guide for setting up and configuring email notifications using IONOS SMTP server.

---

## Table of Contents

1. [IONOS Email Account Setup](#ionos-email-account-setup)
2. [DNS Configuration (SPF, DKIM, DMARC)](#dns-configuration)
3. [Application SMTP Configuration](#application-smtp-configuration)
4. [GitHub Secrets Setup](#github-secrets-setup)
5. [Testing Email Delivery](#testing-email-delivery)
6. [Troubleshooting](#troubleshooting)
7. [Best Practices](#best-practices)

---

## IONOS Email Account Setup

### Step 1: Create Email Account in IONOS

1. Log in to IONOS Control Panel: https://www.ionos.co.uk/
2. Navigate to **Email & Office** → **Email Addresses**
3. Click **Create Email Address**
4. Enter details:
   - **Email address**: `info@my-scrape.co.uk`
   - **Password**: Create a strong password (save this for SMTP configuration)
   - **Mailbox size**: Minimum 2GB recommended
5. Click **Create**

### Step 2: Verify Email Account

1. Wait for email account to activate (usually 5-15 minutes)
2. Test login at webmail: https://mail.ionos.co.uk/
3. Verify you can send/receive test emails

---

## DNS Configuration

Proper DNS records are **critical** for email deliverability. Without these, your emails will likely go to spam.

### SPF (Sender Policy Framework)

SPF tells receiving mail servers which IP addresses are allowed to send email from your domain.

**Add this TXT record to your domain DNS:**

```
Type: TXT
Name: @
Value: v=spf1 include:_spf.perfora.net include:_spf.kundenserver.de ~all
TTL: 3600
```

**Explanation:**
- `v=spf1` - SPF version 1
- `include:_spf.perfora.net` - IONOS mail servers (UK)
- `include:_spf.kundenserver.de` - IONOS mail servers (DE)
- `~all` - Soft fail for unauthorized servers

**How to add in IONOS:**
1. Go to **Domains & SSL** → Your domain
2. Click **DNS**
3. Add TXT record with value above

**Verify SPF:**
```bash
nslookup -type=txt my-scrape.co.uk
```

Should show the SPF record in response.

---

### DKIM (DomainKeys Identified Mail)

DKIM adds a digital signature to your emails to verify they haven't been tampered with.

**IONOS automatically configures DKIM** for hosted email accounts. No manual setup required!

**Verify DKIM is active:**

1. Send a test email from your IONOS account
2. Check email headers in Gmail:
   - Open email → Click three dots → **Show original**
   - Look for: `DKIM=PASS`

**If DKIM is missing:**
1. Contact IONOS support
2. Request DKIM activation for your domain
3. They will add the necessary DNS records

---

### DMARC (Domain-based Message Authentication)

DMARC tells receiving servers what to do with emails that fail SPF/DKIM checks.

**Add this TXT record to your domain DNS:**

```
Type: TXT
Name: _dmarc
Value: v=DMARC1; p=none; rua=mailto:info@my-scrape.co.uk; pct=100
TTL: 3600
```

**Explanation:**
- `v=DMARC1` - DMARC version 1
- `p=none` - Policy: Monitor only (don't reject)
- `rua=mailto:info@my-scrape.co.uk` - Send aggregate reports here
- `pct=100` - Apply policy to 100% of emails

**Progressive DMARC policy (recommended):**

**Phase 1 (Monitor - 2 weeks):**
```
v=DMARC1; p=none; rua=mailto:info@my-scrape.co.uk; pct=100
```

**Phase 2 (Quarantine - 2 weeks):**
```
v=DMARC1; p=quarantine; rua=mailto:info@my-scrape.co.uk; pct=100
```

**Phase 3 (Reject - Production):**
```
v=DMARC1; p=reject; rua=mailto:info@my-scrape.co.uk; pct=100
```

**Verify DMARC:**
```bash
nslookup -type=txt _dmarc.my-scrape.co.uk
```

---

### DNS Configuration Summary

**Required DNS records for email deliverability:**

| Type | Name | Value | Priority |
|------|------|-------|----------|
| TXT | @ | `v=spf1 include:_spf.perfora.net include:_spf.kundenserver.de ~all` | Critical |
| TXT | _dmarc | `v=DMARC1; p=none; rua=mailto:info@my-scrape.co.uk; pct=100` | Critical |
| DKIM | (auto) | Configured by IONOS | Critical |

**Propagation time:** 1-48 hours (usually <2 hours)

**Check DNS propagation:**
- https://dnschecker.org/
- https://mxtoolbox.com/SuperTool.aspx

---

## Application SMTP Configuration

### IONOS SMTP Server Settings

**Server details:**

```
SMTP Host: smtp.ionos.co.uk
SMTP Port: 587 (STARTTLS)
Encryption: TLS (not SSL)
Authentication: Required
```

**Alternative ports:**
- **Port 587**: STARTTLS (recommended)
- **Port 465**: SSL/TLS (legacy, works but not recommended)
- **Port 25**: Unencrypted (blocked by most ISPs, do not use)

---

### Environment Variables

**Required variables in `.env` files:**

```bash
# SMTP Configuration
SMTP_HOST=smtp.ionos.co.uk
SMTP_PORT=587
SMTP_USER=info@my-scrape.co.uk
SMTP_USERNAME=info@my-scrape.co.uk
SMTP_PASSWORD=your_ionos_email_password
SMTP_FROM_EMAIL=info@my-scrape.co.uk
SMTP_FROM_NAME=Rightmove Property Alerts
SMTP_USE_TLS=true
FROM_NAME=Rightmove Property Alerts

# Recipients (comma-separated)
NOTIFICATION_EMAILS=recipient1@example.com,recipient2@example.com
```

**Notes:**
- `SMTP_USER` and `SMTP_USERNAME` should be **identical**
- `SMTP_PASSWORD` is your IONOS email account password
- `SMTP_FROM_EMAIL` must match `SMTP_USER`
- `FROM_NAME` is the display name in recipient's inbox

---

### Docker Compose Configuration

**File: `docker-compose.yml`**

```yaml
services:
  postgres_worker:
    environment:
      # SMTP Configuration
      SMTP_HOST: ${SMTP_HOST}
      SMTP_PORT: ${SMTP_PORT}
      SMTP_USERNAME: ${SMTP_USERNAME}
      SMTP_PASSWORD: ${SMTP_PASSWORD}
      SMTP_USE_TLS: ${SMTP_USE_TLS}
      FROM_NAME: ${FROM_NAME}
      NOTIFICATION_EMAILS: ${NOTIFICATION_EMAILS}
```

**File: `docker-compose.prod.yml`**

```yaml
services:
  postgres_worker:
    environment:
      SMTP_HOST: ${SMTP_HOST}
      SMTP_PORT: ${SMTP_PORT:-587}
      SMTP_USERNAME: ${SMTP_USER}
      SMTP_PASSWORD: ${SMTP_PASSWORD}
      SMTP_USE_TLS: "true"
      FROM_NAME: ${SMTP_FROM_NAME:-Rightmove Property Alerts}
      NOTIFICATION_EMAILS: ${NOTIFICATION_EMAILS:-}
```

---

## GitHub Secrets Setup

**Never commit email passwords to Git!** Use GitHub Secrets for production.

### Step 1: Add Secrets to GitHub

1. Go to: `https://github.com/YOUR_USERNAME/movePaser/settings/secrets/actions`
2. Click **"New repository secret"**
3. Add these secrets:

| Secret Name | Value | Example |
|-------------|-------|---------|
| `SMTP_USER` | Your IONOS email | `info@my-scrape.co.uk` |
| `SMTP_PASSWORD` | Your IONOS email password | `YourStrongPassword123!` |

### Step 2: Use Secrets in GitHub Actions

**File: `.github/workflows/deploy-production.yml`**

```yaml
- name: Update environment
  run: |
    cat > .env.prod << 'ENVEOF'
    # SMTP (IONOS)
    SMTP_HOST=smtp.ionos.co.uk
    SMTP_PORT=587
    SMTP_USER=${{ secrets.SMTP_USER }}
    SMTP_USERNAME=${{ secrets.SMTP_USER }}
    SMTP_PASSWORD=${{ secrets.SMTP_PASSWORD }}
    SMTP_FROM_EMAIL=${{ secrets.SMTP_USER }}
    SMTP_FROM_NAME=Rightmove Property Alerts
    FROM_NAME=Rightmove Property Alerts
    SMTP_USE_TLS=true
    NOTIFICATION_EMAILS=
    ENVEOF
```

**Security features:**
- Secrets are encrypted at rest
- Never exposed in logs
- Only accessible during workflow execution
- Can be rotated without code changes

---

## Testing Email Delivery

### Test 1: SMTP Connection Test

**Using telnet (on VPS):**

```bash
telnet smtp.ionos.co.uk 587
```

**Expected output:**
```
220 smtp.ionos.co.uk ESMTP
```

Type `QUIT` and press Enter to exit.

**If connection fails:**
- Check firewall: `sudo ufw status`
- Check DNS resolution: `nslookup smtp.ionos.co.uk`
- Try alternative port 465

---

### Test 2: Send Test Email from Python

**Create file: `test_ionos_email.py`**

```python
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# Configuration
SMTP_HOST = "smtp.ionos.co.uk"
SMTP_PORT = 587
SMTP_USER = "info@my-scrape.co.uk"
SMTP_PASSWORD = "your_password_here"
FROM_EMAIL = "info@my-scrape.co.uk"
FROM_NAME = "Rightmove Property Alerts"
TO_EMAIL = "your_test_recipient@gmail.com"

# Create message
msg = MIMEMultipart('alternative')
msg['Subject'] = "Test Email from IONOS SMTP"
msg['From'] = f"{FROM_NAME} <{FROM_EMAIL}>"
msg['To'] = TO_EMAIL

# Email body
html = """
<html>
  <body>
    <h2>Test Email</h2>
    <p>This is a test email sent from IONOS SMTP server.</p>
    <p>If you receive this, your email configuration is working correctly!</p>
  </body>
</html>
"""

msg.attach(MIMEText(html, 'html'))

# Send email
try:
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as server:
        server.set_debuglevel(1)  # Show debug output
        server.starttls()
        server.login(SMTP_USER, SMTP_PASSWORD)
        server.sendmail(FROM_EMAIL, TO_EMAIL, msg.as_string())

    print("\n✓ Email sent successfully!")

except Exception as e:
    print(f"\n✗ Email failed: {e}")
```

**Run test:**

```bash
# On VPS
cd /opt/movepaser
python test_ionos_email.py
```

**Success output:**
```
send: 'ehlo ...'
reply: b'250-smtp.ionos.co.uk'
send: 'STARTTLS\r\n'
reply: b'220 2.0.0 Ready to start TLS'
send: 'AUTH PLAIN ...'
reply: b'235 2.7.0 Authentication successful'
send: 'mail FROM:<info@my-scrape.co.uk> ...'
send: 'rcpt TO:<recipient@gmail.com> ...'
send: 'DATA\r\n'
reply: b'250 2.0.0 Ok: queued as ...'

✓ Email sent successfully!
```

---

### Test 3: Check Email Headers

After sending a test email, check if it passes authentication:

1. **Open email in Gmail**
2. Click **three dots** → **Show original**
3. Check for these headers:

```
SPF: PASS
DKIM: PASS
DMARC: PASS
```

**Example good headers:**
```
Received-SPF: pass (google.com: domain of info@my-scrape.co.uk designates 217.160.xxx.xxx as permitted sender)
Authentication-Results: mx.google.com;
  spf=pass (google.com: domain of info@my-scrape.co.uk designates 217.160.xxx.xxx as permitted sender)
  dkim=pass header.i=@my-scrape.co.uk
  dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=my-scrape.co.uk
```

---

### Test 4: Application Email Test

**Trigger email notification manually:**

```bash
# On VPS
PGPASSWORD="<DB_PASSWORD from .env.prod>" psql -h localhost -U postgres -d rightmove_scraper << EOF
-- Queue email task
INSERT INTO task_queue (channel, payload, status, created_at)
VALUES (
  'task_email',
  '{"action": "test", "recipient": "your_email@example.com"}',
  'pending',
  NOW()
);

-- Notify worker
NOTIFY task_email;
EOF

# Watch logs
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker
```

**Expected logs:**
```
[postgres_worker_1] Received notification on channel: task_email
[email_worker] Sending email to: your_email@example.com
[email_worker] Email sent successfully
```

---

## Troubleshooting

### Issue 1: Authentication Failed

**Error:**
```
SMTPAuthenticationError: (535, b'5.7.8 Authentication failed')
```

**Causes:**
1. Wrong password
2. Wrong username (must be full email address)
3. Account not activated yet

**Solutions:**
```bash
# Test login at webmail first
# Visit: https://mail.ionos.co.uk/
# Use: info@my-scrape.co.uk + your password

# If webmail login fails, reset password in IONOS control panel

# Verify credentials in .env.prod
cat /opt/movepaser/.env.prod | grep SMTP
```

---

### Issue 2: Connection Timeout

**Error:**
```
TimeoutError: [Errno 110] Connection timed out
```

**Causes:**
1. Firewall blocking port 587
2. Wrong SMTP host
3. Network issues

**Solutions:**
```bash
# Test connection
telnet smtp.ionos.co.uk 587

# Check firewall
sudo ufw status

# Allow SMTP port (if blocked)
sudo ufw allow out 587/tcp
sudo ufw allow out 465/tcp

# Test DNS resolution
nslookup smtp.ionos.co.uk

# Try alternative port
# Change SMTP_PORT from 587 to 465
```

---

### Issue 3: Emails Going to Spam

**Causes:**
1. Missing SPF/DKIM/DMARC records
2. Poor email reputation
3. Content triggers spam filters

**Solutions:**

**Check DNS records:**
```bash
# SPF
nslookup -type=txt my-scrape.co.uk

# DMARC
nslookup -type=txt _dmarc.my-scrape.co.uk

# MX records
nslookup -type=mx my-scrape.co.uk
```

**Test deliverability:**
- Send to: https://www.mail-tester.com/
- Check score (aim for 10/10)

**Improve content:**
- Avoid spam trigger words (FREE, ACT NOW, etc.)
- Use plain text version alongside HTML
- Include unsubscribe link
- Don't use URL shorteners
- Maintain consistent from address

---

### Issue 4: Missing Environment Variables

**Error in logs:**
```
WARNING: The "SMTP_USERNAME" variable is not set
WARNING: The "FROM_NAME" variable is not set
```

**Solution:**

```bash
# Check .env.prod
nano /opt/movepaser/.env.prod

# Ensure these are present:
SMTP_USER=info@my-scrape.co.uk
SMTP_USERNAME=info@my-scrape.co.uk
FROM_NAME=Rightmove Property Alerts

# Restart containers
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml restart
```

---

### Issue 5: TLS/SSL Errors

**Error:**
```
ssl.SSLError: [SSL: WRONG_VERSION_NUMBER]
```

**Causes:**
1. Using SSL port (465) with STARTTLS
2. Using TLS port (587) without STARTTLS
3. Certificate verification issues

**Solutions:**

**For port 587 (recommended):**
```bash
SMTP_PORT=587
SMTP_USE_TLS=true
```

**For port 465 (legacy):**
```bash
SMTP_PORT=465
SMTP_USE_TLS=true
# Note: Some libraries treat this as implicit SSL
```

---

## Best Practices

### 1. Email Sending Limits

**IONOS limits:**
- **Per hour**: ~500 emails
- **Per day**: ~3,000 emails
- **Concurrent connections**: ~5

**Recommendations:**
- Batch emails (send multiple properties in one email)
- Implement rate limiting
- Monitor bounce rates

**Rate limiting example:**
```python
import time

def send_batch_emails(recipients, batch_size=50):
    for i in range(0, len(recipients), batch_size):
        batch = recipients[i:i+batch_size]
        send_emails(batch)
        time.sleep(60)  # Wait 1 minute between batches
```

---

### 2. Email Content Best Practices

**Subject lines:**
- Keep under 50 characters
- Include property count: "13 New Properties in Reading"
- Avoid spam triggers: "FREE", "ACT NOW", "!!!"

**HTML emails:**
- Use inline CSS (not external stylesheets)
- Include alt text for images
- Provide plain text alternative
- Test on multiple email clients

**Unsubscribe:**
- Always include unsubscribe link
- Honor opt-outs within 24 hours
- Required by GDPR and CAN-SPAM

---

### 3. Monitoring & Logging

**Track email metrics:**
```sql
-- Email delivery stats (last 7 days)
SELECT
    DATE(sent_at) as date,
    COUNT(*) as emails_sent,
    COUNT(*) FILTER (WHERE delivery_status = 'delivered') as delivered,
    COUNT(*) FILTER (WHERE delivery_status = 'failed') as failed,
    COUNT(*) FILTER (WHERE delivery_status = 'bounced') as bounced
FROM email_batches
WHERE sent_at >= NOW() - INTERVAL '7 days'
GROUP BY DATE(sent_at)
ORDER BY date DESC;
```

**Monitor bounce rates:**
- **Hard bounces** (invalid email): Remove from list
- **Soft bounces** (mailbox full): Retry later
- **Bounce rate > 5%**: Investigate list quality

---

### 4. Security Recommendations

**Password management:**
- Use strong passwords (16+ characters)
- Rotate passwords every 90 days
- Never commit passwords to Git
- Use GitHub Secrets for production

**SMTP security:**
- Always use TLS (port 587 or 465)
- Never use unencrypted (port 25)
- Limit SMTP access to trusted IPs (if possible)

**Application security:**
- Validate email addresses before sending
- Sanitize user input in email content
- Log all email sends for audit trail
- Implement retry logic with exponential backoff

---

### 5. Compliance (GDPR)

**Requirements:**
- Obtain explicit consent before sending emails
- Provide clear unsubscribe mechanism
- Honor opt-out requests within 24 hours
- Store consent records with timestamps
- Delete user data upon request

**Implementation:**
```sql
-- User consent tracking
SELECT
    email,
    send_notification,
    created_at as consent_date,
    updated_at as last_updated
FROM users
WHERE send_notification = true;
```

---

## Email Deliverability Checklist

Before going to production, verify:

- [ ] SPF record configured
- [ ] DKIM enabled (check with IONOS)
- [ ] DMARC record configured
- [ ] DNS records propagated (48 hours)
- [ ] Test email sent successfully
- [ ] Email passes SPF/DKIM/DMARC checks
- [ ] Email not going to spam
- [ ] Mail-tester.com score > 8/10
- [ ] Unsubscribe link working
- [ ] SMTP credentials in GitHub Secrets
- [ ] Environment variables configured
- [ ] Rate limiting implemented
- [ ] Bounce handling implemented
- [ ] Email logs monitored

---

## Quick Reference

### SMTP Settings

```
Server: smtp.ionos.co.uk
Port: 587
Encryption: STARTTLS
Username: info@my-scrape.co.uk
Password: [Your IONOS email password]
From: info@my-scrape.co.uk
From Name: Rightmove Property Alerts
```

### Required DNS Records

```
TXT @ "v=spf1 include:_spf.perfora.net include:_spf.kundenserver.de ~all"
TXT _dmarc "v=DMARC1; p=none; rua=mailto:info@my-scrape.co.uk; pct=100"
```

### Test Commands

```bash
# Test SMTP connection
telnet smtp.ionos.co.uk 587

# Check SPF
nslookup -type=txt my-scrape.co.uk

# Check DMARC
nslookup -type=txt _dmarc.my-scrape.co.uk

# Send test email
python test_ionos_email.py

# Watch email worker logs
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml logs -f postgres_worker | grep email
```

---

## Support Resources

**IONOS Support:**
- UK Phone: 0333 336 5057
- Email: support@ionos.co.uk
- Help Center: https://www.ionos.co.uk/help/

**Email Deliverability Tools:**
- Mail Tester: https://www.mail-tester.com/
- MXToolbox: https://mxtoolbox.com/
- DMARC Analyzer: https://dmarc.postmarkapp.com/

**Documentation:**
- IONOS Email Setup: https://www.ionos.co.uk/help/email/
- SPF Specification: https://tools.ietf.org/html/rfc7208
- DKIM Specification: https://tools.ietf.org/html/rfc6376
- DMARC Specification: https://tools.ietf.org/html/rfc7489

---

**Last Updated:** 2026-03-09
**Email Account:** info@my-scrape.co.uk
**Domain:** my-scrape.co.uk
**SMTP Provider:** IONOS UK
