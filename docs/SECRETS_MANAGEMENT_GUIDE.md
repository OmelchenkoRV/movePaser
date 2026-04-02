# Secrets Management & Security Guide

## Handling Passwords and Secrets with GitHub Actions

---

## Table of Contents

1. [Security Principles](#security-principles)
2. [Local Development Secrets](#local-development-secrets)
3. [GitHub Secrets for CI/CD](#github-secrets-for-cicd)
4. [Production Secrets Management](#production-secrets-management)
5. [GitHub Actions Integration](#github-actions-integration)
6. [Secret Rotation Strategy](#secret-rotation-strategy)
7. [Security Best Practices](#security-best-practices)
8. [Emergency Response](#emergency-response)

---

## Security Principles

### Never Commit Secrets to Git

❌ **NEVER do this**:
```bash
# .env
DB_PASSWORD=mysecretpassword123  # Committed to Git - EXPOSED!
```

✅ **Always do this**:
```bash
# .gitignore
.env
.env.local
.env.prod
.env.*
!.env.*.example

# Only commit examples with placeholder values
# .env.local.example
DB_PASSWORD=CHANGE_THIS_PASSWORD
```

### Defense in Depth

Use multiple layers of security:
1. **.gitignore** - Prevent accidental commits
2. **GitHub Secrets** - Encrypted storage for CI/CD
3. **VPS Environment** - Secure file permissions
4. **Secret scanning** - Automatic detection of leaked secrets
5. **Encryption at rest** - Encrypted backups

---

## Local Development Secrets

### Strategy: .env.local (Gitignored)

**Purpose**: Development on your local machine

**Location**: Project root, `.env.local`

**Security**:
- File permissions: `600` (owner read/write only)
- Never committed to Git
- Use weak passwords (it's localhost)
- Can be regenerated anytime

### Setup

```bash
# Create from example
cp .env.local.example .env.local

# Edit with your local passwords
nano .env.local

# Secure permissions (Linux/Mac)
chmod 600 .env.local

# Windows: Right-click → Properties → Security → Advanced
# Remove all users except yourself
```

### .env.local.example (Committed to Git)

```bash
# Local Development Environment - Example Configuration
# Copy this to .env.local and fill in real values

# Environment
DEPLOY_ENV=local

# Database (External PostgreSQL on host)
DB_HOST=host.docker.internal
DB_PORT=5432
DB_NAME=rightmove
DB_USER=postgres
DB_PASSWORD=CHANGE_ME_local_dev_password

# MinIO (Local)
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=CHANGE_ME_local_minio_password
MINIO_ENDPOINT=minio:9000
MINIO_BUCKET_NAME=property-images
MINIO_SECURE=false

# SMTP (Local - use test account)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your.test.email@gmail.com
SMTP_PASSWORD=CHANGE_ME_gmail_app_password
SMTP_FROM_EMAIL=your.test.email@gmail.com
SMTP_FROM_NAME=Rightmove Scraper (DEV)

# Application
TZ=Europe/London
SCRAPER_HEADLESS=false
SCRAPER_DEBUG_HTML=true
```

**Note**: These are example values, not real secrets.

---

## GitHub Secrets for CI/CD

### Purpose

Store production secrets securely in GitHub for automated deployments.

### How GitHub Secrets Work

```
┌─────────────────────────────────────────────────────────┐
│                    GitHub Secrets                        │
│                  (Encrypted at Rest)                     │
├─────────────────────────────────────────────────────────┤
│                                                           │
│  VPS_SSH_KEY: -----BEGIN OPENSSH PRIVATE KEY-----        │
│  DB_PASSWORD: xK9mP2qR5tL8wN...                         │
│  MINIO_ROOT_PASSWORD: yT7nQ3pS6uM9vB...                 │
│  SMTP_PASSWORD: zU8oR4qT7wL0xC...                       │
│                                                           │
└─────────────────────────────────────────────────────────┘
                           │
                           │ Injected at runtime
                           ▼
                ┌────────────────────┐
                │  GitHub Actions    │
                │  Workflow          │
                │  (CI/CD)           │
                └────────────────────┘
                           │
                           │ Deploy
                           ▼
                ┌────────────────────┐
                │   IONOS VPS        │
                │   .env.prod        │
                └────────────────────┘
```

### Setup GitHub Secrets

**1. Navigate to Repository Settings**:
```
GitHub.com → Your Repository → Settings → Secrets and variables → Actions
```

**2. Click "New repository secret"**

**3. Add each secret**:

| Secret Name | Description | Example Value |
|------------|-------------|---------------|
| `VPS_HOST` | VPS IP address | `123.45.67.89` |
| `VPS_USER` | SSH username | `root` |
| `VPS_SSH_KEY` | SSH private key (entire content) | `-----BEGIN OPENSSH PRIVATE KEY-----\n...` |
| `DB_PASSWORD` | PostgreSQL password | `xK9mP2qR5tL8wN4bC6vH` |
| `MINIO_ROOT_PASSWORD` | MinIO admin password | `yT7nQ3pS6uM9vB2dE5hK` |
| `SMTP_USER` | IONOS email address | `noreply@yourdomain.com` |
| `SMTP_PASSWORD` | IONOS email password | `zU8oR4qT7wL0xC3fG6jM` |

**Important**: Never share, log, or echo these secrets in workflows!

### Generate Strong Passwords

Use a password generator:

```bash
# Linux/Mac - Generate random 32-character password
openssl rand -base64 32

# Or use a password manager:
# - 1Password
# - LastPass
# - Bitwarden

# Example outputs:
xK9mP2qR5tL8wN4bC6vH1sG3dF7jM0pL
yT7nQ3pS6uM9vB2dE5hK8nA4cF6zH9mR
```

**Password requirements**:
- Minimum 20 characters
- Mix of upper/lowercase letters, numbers, symbols
- Unique for each service
- Randomly generated (not memorable)

### Generate SSH Key for GitHub Actions

```bash
# On your local machine
ssh-keygen -t ed25519 -f ~/.ssh/github_actions_deploy -C "github-actions-deploy"

# Enter a strong passphrase (or leave empty for automation)
# Press Enter twice for no passphrase

# You now have:
# - Private key: ~/.ssh/github_actions_deploy
# - Public key: ~/.ssh/github_actions_deploy.pub
```

**Add public key to VPS**:
```bash
# Copy public key to VPS
ssh-copy-id -i ~/.ssh/github_actions_deploy.pub root@YOUR_VPS_IP

# Or manually:
cat ~/.ssh/github_actions_deploy.pub
# Copy output, then on VPS:
echo "ssh-ed25519 AAAAC3Nza..." >> ~/.ssh/authorized_keys
```

**Add private key to GitHub Secrets**:
```bash
# Display private key
cat ~/.ssh/github_actions_deploy

# Copy ENTIRE output including BEGIN/END lines
# Add to GitHub Secrets as VPS_SSH_KEY
```

---

## Production Secrets Management

### Strategy: Two-Layer Approach

**Layer 1: GitHub Secrets** (Encrypted, managed by GitHub)
- Used by GitHub Actions during deployment
- Never stored on disk
- Injected at runtime

**Layer 2: .env.prod on VPS** (File-based, secured by permissions)
- Created by GitHub Actions during deployment
- Stored on VPS with restricted permissions
- Only accessible by application

### How It Works

```yaml
# .github/workflows/deploy-production.yml

- name: Create .env.prod on VPS
  run: |
    ssh -i ~/.ssh/deploy_key ${{ secrets.VPS_USER }}@${{ secrets.VPS_HOST }} << 'ENDSSH'
      cd /opt/movepaser

      # Create .env.prod from GitHub Secrets
      cat > .env.prod << 'EOF'
      DEPLOY_ENV=prod
      DB_HOST=localhost
      DB_PORT=5432
      DB_NAME=rightmove
      DB_USER=postgres
      DB_PASSWORD=${{ secrets.DB_PASSWORD }}
      MINIO_ROOT_PASSWORD=${{ secrets.MINIO_ROOT_PASSWORD }}
      SMTP_USER=${{ secrets.SMTP_USER }}
      SMTP_PASSWORD=${{ secrets.SMTP_PASSWORD }}
      EOF

      # Secure permissions (owner read/write only)
      chmod 600 .env.prod
      chown moveparser:moveparser .env.prod
    ENDSSH
```

**Security features**:
- ✅ Secrets never in Git
- ✅ Created fresh on each deployment
- ✅ File permissions restrict access
- ✅ Secrets encrypted in GitHub
- ✅ No plaintext in workflow logs

---

## GitHub Actions Integration

### Updated Deployment Workflow

**File**: `.github/workflows/deploy-production.yml`

```yaml
name: Deploy to Production (IONOS VPS)

on:
  push:
    branches:
      - main
  workflow_dispatch:  # Manual trigger

jobs:
  deploy:
    runs-on: ubuntu-latest

    steps:
      - name: Checkout code
        uses: actions/checkout@v4

      - name: Setup SSH
        run: |
          mkdir -p ~/.ssh
          echo "${{ secrets.VPS_SSH_KEY }}" > ~/.ssh/deploy_key
          chmod 600 ~/.ssh/deploy_key
          ssh-keyscan -H ${{ secrets.VPS_HOST }} >> ~/.ssh/known_hosts

      - name: Create backup before deployment
        run: |
          ssh -i ~/.ssh/deploy_key ${{ secrets.VPS_USER }}@${{ secrets.VPS_HOST }} << 'ENDSSH'
            cd /opt/movepaser
            ./scripts/backup_database.sh
          ENDSSH

      - name: Transfer code to VPS
        run: |
          rsync -avz --delete -e "ssh -i ~/.ssh/deploy_key" \
            --exclude='.git' \
            --exclude='.env.local' \
            --exclude='.env.prod' \
            --exclude='scraper/debug_html' \
            --exclude='__pycache__' \
            --exclude='.venv' \
            ./ ${{ secrets.VPS_USER }}@${{ secrets.VPS_HOST }}:/opt/movepaser/

      - name: Create production environment file
        run: |
          ssh -i ~/.ssh/deploy_key ${{ secrets.VPS_USER }}@${{ secrets.VPS_HOST }} << 'ENDSSH'
            cd /opt/movepaser

            # Create .env.prod with secrets from GitHub
            cat > .env.prod << 'EOF'
          DEPLOY_ENV=prod

          # Database
          DB_HOST=localhost
          DB_PORT=5432
          DB_NAME=rightmove
          DB_USER=postgres
          DB_PASSWORD=${{ secrets.DB_PASSWORD }}

          # MinIO
          MINIO_ROOT_USER=minioadmin
          MINIO_ROOT_PASSWORD=${{ secrets.MINIO_ROOT_PASSWORD }}
          MINIO_ENDPOINT=minio:9000
          MINIO_BUCKET_NAME=property-images
          MINIO_SECURE=false

          # SMTP
          SMTP_HOST=smtp.ionos.co.uk
          SMTP_PORT=587
          SMTP_USER=${{ secrets.SMTP_USER }}
          SMTP_PASSWORD=${{ secrets.SMTP_PASSWORD }}
          SMTP_FROM_EMAIL=${{ secrets.SMTP_USER }}
          SMTP_FROM_NAME=Rightmove Property Alerts

          # Application
          TZ=Europe/London
          SCRAPER_HEADLESS=true
          SCRAPER_DEBUG_HTML=false
          EOF

            # Secure permissions
            chmod 600 .env.prod
            chown moveparser:moveparser .env.prod
          ENDSSH

      - name: Deploy application
        run: |
          ssh -i ~/.ssh/deploy_key ${{ secrets.VPS_USER }}@${{ secrets.VPS_HOST }} << 'ENDSSH'
            cd /opt/movepaser

            # Use wrapper script to deploy
            ./docker-compose.sh build
            ./docker-compose.sh up -d

            # Wait for services
            sleep 10

            # Check health
            ./docker-compose.sh ps
          ENDSSH

      - name: Verify deployment
        run: |
          ssh -i ~/.ssh/deploy_key ${{ secrets.VPS_USER }}@${{ secrets.VPS_HOST }} << 'ENDSSH'
            cd /opt/movepaser

            # Check containers
            ./docker-compose.sh ps

            # Check logs
            ./docker-compose.sh logs --tail=50 postgres_worker
          ENDSSH

      - name: Cleanup SSH key
        if: always()
        run: rm -f ~/.ssh/deploy_key
```

### Security Features in Workflow

✅ **Secrets never logged**:
```yaml
# ❌ NEVER do this:
- run: echo "Password is ${{ secrets.DB_PASSWORD }}"  # EXPOSED IN LOGS!

# ✅ Always do this:
- run: |
    # Use secrets in heredoc (not echoed)
    cat > .env.prod << 'EOF'
    DB_PASSWORD=${{ secrets.DB_PASSWORD }}
    EOF
```

✅ **SSH key cleanup**:
```yaml
- name: Cleanup SSH key
  if: always()  # Runs even if deployment fails
  run: rm -f ~/.ssh/deploy_key
```

✅ **Restricted file permissions**:
```bash
chmod 600 .env.prod  # Only owner can read/write
```

✅ **No secrets in repository**:
```yaml
--exclude='.env.local' \
--exclude='.env.prod' \
```

---

## Secret Rotation Strategy

### When to Rotate Secrets

**Immediately rotate if**:
- Secret exposed in logs or commits
- Team member leaves
- Suspected compromise
- After security incident

**Regularly rotate** (every 90 days):
- Database passwords
- MinIO passwords
- SMTP passwords

### How to Rotate Secrets

#### 1. Generate New Password

```bash
# Generate new password
NEW_PASSWORD=$(openssl rand -base64 32)
echo $NEW_PASSWORD  # Save this!
```

#### 2. Update Database Password

```bash
# On VPS, connect to PostgreSQL
psql -U postgres

# Change password
ALTER USER postgres PASSWORD 'NEW_PASSWORD_HERE';

# Exit
\q
```

#### 3. Update GitHub Secret

1. Go to GitHub → Settings → Secrets → Actions
2. Click on `DB_PASSWORD`
3. Click "Update secret"
4. Paste new password
5. Click "Update secret"

#### 4. Update Local Development

```bash
# Edit .env.local
nano .env.local

# Update DB_PASSWORD
DB_PASSWORD=NEW_PASSWORD_HERE

# Save and exit
```

#### 5. Redeploy

```bash
# Push any commit to trigger deployment
git commit --allow-empty -m "Rotate database password"
git push origin main

# Or manually trigger workflow
# GitHub → Actions → Deploy to Production → Run workflow
```

#### 6. Verify

```bash
# Check deployment succeeded
# GitHub → Actions → Latest workflow run → Should be green

# SSH to VPS and verify
ssh root@YOUR_VPS_IP
cd /opt/movepaser
./docker-compose.sh logs postgres_worker
```

### Rotation Checklist

Use this checklist when rotating secrets:

```markdown
## Secret Rotation Checklist

### Database Password
- [ ] Generate new password
- [ ] Update PostgreSQL password
- [ ] Update GitHub Secret `DB_PASSWORD`
- [ ] Update local `.env.local`
- [ ] Redeploy application
- [ ] Verify connection works
- [ ] Update password manager

### MinIO Password
- [ ] Generate new password
- [ ] Update MinIO admin password
- [ ] Update GitHub Secret `MINIO_ROOT_PASSWORD`
- [ ] Update local `.env.local`
- [ ] Redeploy application
- [ ] Verify MinIO console login
- [ ] Update password manager

### SMTP Password
- [ ] Change password in IONOS Control Panel
- [ ] Update GitHub Secret `SMTP_PASSWORD`
- [ ] Update local `.env.local`
- [ ] Redeploy application
- [ ] Send test email
- [ ] Update password manager
```

---

## Security Best Practices

### 1. Use Password Manager

Store all secrets in a password manager:
- 1Password
- LastPass
- Bitwarden
- KeePass

**Never**:
- Store in plaintext files
- Email passwords
- Store in chat apps
- Write on paper

### 2. Enable GitHub Secret Scanning

GitHub automatically scans for leaked secrets:

**Enable it**:
1. Go to repository Settings
2. Security → Code security and analysis
3. Enable "Secret scanning"
4. Enable "Push protection"

**It will detect**:
- AWS keys
- GitHub tokens
- Database URLs
- API keys
- Private keys

### 3. Use Environment-Specific Passwords

**Don't reuse passwords** across environments:

```bash
# ❌ BAD - Same password everywhere
Local DB Password:  mypassword123
Prod DB Password:   mypassword123  # DANGER!

# ✅ GOOD - Different passwords
Local DB Password:  xK9mP2qR5tL8wN (weak is fine)
Prod DB Password:   yT7nQ3pS6uM9vB2dE5hK8nA4cF (strong)
```

### 4. Limit Access

**GitHub repository**:
- Make repository private
- Limit collaborators to trusted team members
- Use branch protection on `main`

**VPS**:
- Disable root SSH login (use sudo user)
- Use SSH keys only (no passwords)
- Configure firewall (UFW)
- Enable fail2ban

**Secrets**:
- Don't share passwords via email/chat
- Use password manager sharing features
- Rotate when team members leave

### 5. Monitor for Leaks

**Check Git history**:
```bash
# Search for accidentally committed secrets
git log -p | grep -i "password"
git log -p | grep -i "secret"
git log -p | grep -i "api_key"
```

**Use GitHub scanning**:
- Repository → Security → Secret scanning alerts

**Use third-party tools**:
- GitGuardian
- TruffleHog
- git-secrets

### 6. Secure Backups

**Encrypt database backups**:

```bash
# In backup script
#!/bin/bash
BACKUP_DIR="/opt/movepaser/backups"
DATE=$(date +%Y%m%d_%H%M%S)
BACKUP_FILE="$BACKUP_DIR/rightmove_$DATE.sql.gz"
ENCRYPTED_FILE="$BACKUP_FILE.gpg"

# Create backup
docker compose exec -T postgres pg_dump -U postgres rightmove | gzip > $BACKUP_FILE

# Encrypt with GPG
gpg --symmetric --cipher-algo AES256 $BACKUP_FILE

# Remove unencrypted backup
rm $BACKUP_FILE

# Result: rightmove_20260308_030000.sql.gz.gpg (encrypted)
```

**To restore**:
```bash
# Decrypt
gpg --decrypt backup.sql.gz.gpg | gunzip | psql -U postgres rightmove
```

### 7. Audit Logs

**Enable PostgreSQL logging**:

```bash
# postgresql.conf
log_connections = on
log_disconnections = on
log_duration = on
log_statement = 'all'
```

**Review logs regularly**:
```bash
# Check who's connecting
tail -f /var/log/postgresql/postgresql-15-main.log
```

---

## Emergency Response

### If Secrets Are Leaked

**1. Immediate Actions** (within 5 minutes):

```bash
# Rotate ALL compromised secrets immediately

# Database
psql -U postgres -c "ALTER USER postgres PASSWORD 'NEW_EMERGENCY_PASSWORD';"

# MinIO - restart with new password
# IONOS Email - change in control panel

# Update GitHub Secrets
# Update .env.prod on VPS
```

**2. Investigation** (within 1 hour):

- Check Git history for leak
- Check GitHub Actions logs
- Check access logs on VPS
- Identify scope of exposure

**3. Remediation** (within 24 hours):

- Rotate all secrets (even if not leaked)
- Review and update security practices
- Enable additional monitoring
- Document incident

**4. Prevention**:

- Enable push protection
- Add pre-commit hooks
- Mandatory code review
- Security training

### Remove Secret from Git History

**If you accidentally commit a secret**:

```bash
# ⚠️ WARNING: This rewrites Git history!

# Install BFG Repo-Cleaner
# Download from: https://rtyley.github.io/bfg-repo-cleaner/

# Replace all instances of secret
bfg --replace-text passwords.txt

# passwords.txt:
# OLD_PASSWORD==>REDACTED
# old_api_key==>REDACTED

# Clean up
git reflog expire --expire=now --all
git gc --prune=now --aggressive

# Force push (⚠️ Destructive!)
git push --force --all
```

**Better approach**: Treat the secret as leaked and rotate immediately.

---

## Updated .gitignore

Ensure all secret files are ignored:

```gitignore
# Environment files with secrets
.env
.env.local
.env.prod
.env.production
.env.*.local
.env.*.prod

# Allow example files (no real secrets)
!.env.*.example

# SSH keys
*.pem
*.key
id_rsa
id_ed25519

# Backup files (may contain passwords)
*.sql
*.sql.gz
*.dump

# Logs (may contain sensitive data)
*.log
logs/

# Database data
*.db
*.sqlite

# Password files
passwords.txt
secrets.txt
credentials.*
```

---

## Verification Checklist

Before deployment, verify:

### GitHub Secrets
- [ ] All secrets added to GitHub
- [ ] No placeholder values (CHANGE_ME)
- [ ] SSH key is private key (not public)
- [ ] Secrets are strong (20+ characters)

### Local Development
- [ ] .env.local created and gitignored
- [ ] .env.local has weak passwords (it's local)
- [ ] .env.local NOT committed to Git

### Production
- [ ] .env.prod created on VPS during deployment
- [ ] .env.prod has strong passwords
- [ ] .env.prod permissions: 600
- [ ] .env.prod NOT in Git repository

### Git Repository
- [ ] .gitignore includes all .env* files
- [ ] No secrets in git history
- [ ] Secret scanning enabled
- [ ] Push protection enabled
- [ ] Repository is private

### Deployment
- [ ] GitHub Actions workflow tested
- [ ] Deployment creates .env.prod correctly
- [ ] Application starts successfully
- [ ] Database connection works
- [ ] No secrets in workflow logs

---

## Summary

### Secrets Storage Strategy

| Secret | Local Dev | GitHub | Production VPS |
|--------|-----------|--------|----------------|
| **Database password** | `.env.local` (weak) | GitHub Secret | `.env.prod` (strong) |
| **MinIO password** | `.env.local` (weak) | GitHub Secret | `.env.prod` (strong) |
| **SMTP password** | `.env.local` (test acct) | GitHub Secret | `.env.prod` (real) |
| **SSH private key** | `~/.ssh/` | GitHub Secret | `~/.ssh/authorized_keys` (public) |

### Key Principles

1. ✅ **Never commit secrets to Git**
2. ✅ **Use GitHub Secrets for CI/CD**
3. ✅ **Generate strong production passwords**
4. ✅ **Rotate secrets regularly**
5. ✅ **Monitor for leaks**
6. ✅ **Secure file permissions**
7. ✅ **Use password manager**
8. ✅ **Different passwords per environment**

### Recommended Tools

- **Password Manager**: 1Password, Bitwarden
- **Secret Scanning**: GitHub Secret Scanning, GitGuardian
- **Password Generation**: `openssl rand -base64 32`
- **Encryption**: GPG for backup encryption

---

**Your secrets are now secure!** 🔒
