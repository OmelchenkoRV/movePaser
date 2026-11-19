# IONOS VPS Complete Deployment Guide

Complete deployment guide for Rightmove Property Scraper to IONOS VPS with email configuration and CI/CD automation.

---

## Table of Contents

### Part 1: VPS Deployment
1. [Prerequisites](#prerequisites)
2. [Order IONOS VPS](#step-1-order-ionos-vps)
3. [Initial Server Setup](#step-2-initial-server-setup)
4. [Install Docker & Dependencies](#step-3-install-docker--dependencies)
5. [Transfer Your Code](#step-4-transfer-your-code)
6. [Configure Environment](#step-5-configure-environment)
7. [Setup Database](#step-6-setup-database)
8. [Start Application](#step-7-start-application)
9. [Setup Scheduled Tasks](#step-8-setup-scheduled-tasks)
10. [Monitoring & Logging](#step-9-monitoring--logging)
11. [Backup Strategy](#step-10-backup-strategy)
12. [Security Hardening](#step-11-security-hardening)

### Part 2: Email Configuration
13. [IONOS Email Setup](#step-12-ionos-email-setup)
14. [Configure SMTP](#step-13-configure-smtp)
15. [DNS Configuration for Email](#step-14-dns-configuration)
16. [Test Email Sending](#step-15-test-email-sending)

### Part 3: GitHub CI/CD
17. [GitHub Repository Setup](#step-16-github-repository-setup)
18. [GitHub Secrets Configuration](#step-17-github-secrets-configuration)
19. [CI/CD Workflows](#step-18-cicd-workflows)
20. [Automated Deployment](#step-19-automated-deployment)

### Appendix
- [Cost Breakdown](#cost-breakdown)
- [Troubleshooting](#troubleshooting)
- [Quick Reference](#quick-reference-commands)

---

## Part 1: VPS Deployment

## Prerequisites

### What You Need Before Starting

- [ ] IONOS account created
- [ ] Payment method ready
- [ ] SSH client installed (PuTTY for Windows, or built-in terminal for Mac/Linux)
- [ ] Your code repository ready (or local files to transfer)
- [ ] Domain name (optional, for email)

### Recommended Local Tools

```bash
# Windows users: Install Git Bash or WSL
# Download from: https://git-scm.com/download/win

# Or install WSL (Windows Subsystem for Linux)
wsl --install

# Mac/Linux: Already have SSH and SCP
```

---

## Step 1: Order IONOS VPS

### Choose Your Plan

**Recommended**: VPS Linux L (£16/month)

**Order URL**: https://www.ionos.co.uk/hosting/vps-hosting

### Configuration Options

1. **Plan**: VPS Linux L
   - 8 GB RAM
   - 4 vCPU cores
   - 240 GB SSD

2. **Operating System**: Ubuntu 22.04 LTS
   - Most stable for Docker
   - Best community support
   - Long-term support until 2027

3. **Location**: Choose closest to you
   - UK datacenter recommended for UK property scraping
   - Lower latency to Rightmove

4. **Backup**: Optional (£2/month)
   - Recommended for production
   - Automatic snapshots

### After Ordering

You'll receive an email with:
- Server IP address
- Root password
- SSH access details

---

## Step 2: Initial Server Setup

### Connect to Your VPS

```bash
ssh root@YOUR_VPS_IP
# Replace YOUR_VPS_IP with your actual IP
```

First login: You'll be prompted to change the root password.

### Update System

```bash
# Update package list
apt update

# Upgrade all packages
apt upgrade -y
```

### Create Non-Root User

```bash
# Create user
adduser moveparser
# Set password when prompted

# Add to sudo group
usermod -aG sudo moveparser
```

### Configure Firewall

```bash
# Install UFW
apt install ufw -y

# Allow SSH (don't lock yourself out!)
ufw allow 22/tcp

# Allow HTTP/HTTPS (optional)
ufw allow 80/tcp
ufw allow 443/tcp

# Enable firewall
ufw enable

# Check status
ufw status
```

### Set Timezone

```bash
# Set to UK timezone
timedatectl set-timezone Europe/London

# Verify
timedatectl
```

---

## Step 3: Install Docker & Dependencies

### Install Docker

Use the official Docker installation from Docker repository (NOT Ubuntu's docker.io package):

```bash
# Install prerequisites
apt install -y ca-certificates curl gnupg lsb-release

# Add Docker's official GPG key
mkdir -p /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg

# Set up Docker repository
echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(lsb_release -cs) stable" | tee /etc/apt/sources.list.d/docker.list > /dev/null

# Install Docker Engine
apt update
apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# Verify installation
docker --version
docker compose version
```

### Test Docker

```bash
# Run test container
docker run hello-world

# Expected output: "Hello from Docker!"
```

### Install Additional Tools

```bash
# Install utilities
apt install -y \
    git \
    htop \
    vim \
    postgresql-client \
    python3-pip \
    jq
```

---

## Step 4: Transfer Your Code

### Option A: Using Git (Recommended)

```bash
# Create app directory
mkdir -p /opt/movepaser
cd /opt/movepaser

# Clone repository
git clone https://github.com/yourusername/movepaser.git .

# Or if private
git clone https://yourusername:your_token@github.com/yourusername/movepaser.git .
```

### Option B: Transfer Files via SCP

**From your Windows machine**:

```bash
# Navigate to project
cd C:\Users\Rostyslav\PycharmProjects\movePaser

# Transfer files
scp -r * root@YOUR_VPS_IP:/opt/movepaser/

# Exclude debug HTML
scp -r --exclude='scraper/debug_html/*' * root@YOUR_VPS_IP:/opt/movepaser/
```

### Set Permissions

```bash
# Set ownership
chown -R moveparser:moveparser /opt/movepaser

# Set permissions
chmod -R 755 /opt/movepaser
```

---

## Step 5: Configure Environment

### Create Environment File

```bash
cd /opt/movepaser
nano .env
```

### Environment Configuration

```env
# Database Configuration
DB_HOST=postgres
DB_PORT=5432
DB_NAME=rightmove
DB_USER=postgres
DB_PASSWORD=CHANGE_THIS_SECURE_PASSWORD_123
POSTGRES_PASSWORD=CHANGE_THIS_SECURE_PASSWORD_123

# MinIO Configuration
MINIO_ROOT_USER=minioadmin
MINIO_ROOT_PASSWORD=CHANGE_THIS_MINIO_PASSWORD_456
MINIO_ENDPOINT=minio:9000
MINIO_BUCKET_NAME=property-images
MINIO_SECURE=false

# Application Settings
PYTHONUNBUFFERED=1
TZ=Europe/London
SCRAPER_HEADLESS=true
SCRAPER_DEBUG_HTML=false
```

### Secure the .env File

```bash
# Only owner can read/write
chmod 600 .env

# Verify
ls -la .env
```

---

## Step 6: Setup Database

### Build Docker Images

```bash
cd /opt/movepaser

# Build all images
docker compose build
```

### Start Database Container

```bash
# Start PostgreSQL
docker compose up -d postgres

# Wait for it to be ready
docker compose logs -f postgres
# Wait until: "database system is ready to accept connections"
```

### Initialize Database Schema

```bash
# Run setup script
docker compose exec postgres psql -U postgres -d rightmove -f /app/db/setup_database.sql
```

### Verify Database Setup

```bash
# Check tables
docker compose exec postgres psql -U postgres -d rightmove -c "\dt"
```

---

## Step 7: Start Application

### Start All Services

```bash
cd /opt/movepaser

# Start all containers
docker compose up -d

# Check status
docker compose ps
```

### View Logs

```bash
# View all logs
docker compose logs -f

# View specific service
docker compose logs -f postgres_worker

# Last 100 lines
docker compose logs --tail=100 postgres_worker
```

### Test Services

**Test PostgreSQL**:
```bash
docker compose exec postgres psql -U postgres -d rightmove -c "SELECT COUNT(*) FROM properties;"
```

**Test MinIO**:
```bash
curl http://localhost:9000/minio/health/live
```

**Access MinIO Console**:

MinIO's ports are published on the VPS's loopback address only (the
bucket allows downloads without a login), so open an SSH tunnel first:

```bash
ssh -L 9001:127.0.0.1:9001 root@YOUR_VPS_IP
```

- URL: http://localhost:9001
- Username: minioadmin
- Password: (your MINIO_ROOT_PASSWORD)

---

## Step 8: Setup Scheduled Tasks

### Create Scripts Directory

```bash
mkdir -p /opt/movepaser/scripts
```

### Create Scraper Script

```bash
nano /opt/movepaser/scripts/run_scraper.sh
```

**Content**:
```bash
#!/bin/bash
cd /opt/movepaser
docker compose exec -T postgres_worker python -m scraper.run_v2_pom >> /var/log/movepaser/scraper.log 2>&1
```

### Create Backup Script

```bash
nano /opt/movepaser/scripts/backup_database.sh
```

**Content**:
```bash
#!/bin/bash
BACKUP_DIR="/opt/movepaser/backups"
DATE=$(date +%Y%m%d_%H%M%S)
BACKUP_FILE="$BACKUP_DIR/rightmove_$DATE.sql.gz"

mkdir -p $BACKUP_DIR

cd /opt/movepaser
docker compose exec -T postgres pg_dump -U postgres rightmove | gzip > $BACKUP_FILE

# Keep only last 7 days
find $BACKUP_DIR -name "rightmove_*.sql.gz" -mtime +7 -delete

echo "Backup created: $BACKUP_FILE"
```

### Make Scripts Executable

```bash
chmod +x /opt/movepaser/scripts/*.sh
```

### Create Log Directory

```bash
mkdir -p /var/log/movepaser
chown moveparser:moveparser /var/log/movepaser
```

### Setup Cron Jobs

```bash
crontab -e
```

**Add these**:
```bash
# Property scraper - Run daily at 2 AM
0 2 * * * /opt/movepaser/scripts/run_scraper.sh

# Database backup - Run daily at 3 AM
0 3 * * * /opt/movepaser/scripts/backup_database.sh

# Cleanup old logs - Run weekly on Sunday at 4 AM
0 4 * * 0 find /var/log/movepaser -name "*.log" -mtime +30 -delete
```

---

## Step 9: Monitoring & Logging

### View Application Logs

```bash
# All logs
docker compose logs -f

# Scraper logs only
docker compose logs -f postgres_worker | grep SCRAPER

# Last 24 hours
grep "SCRAPER" /var/log/movepaser/scraper.log
```

### Monitor Database Size

```bash
docker compose exec postgres psql -U postgres -c "
SELECT
    pg_size_pretty(pg_database_size('rightmove')) as db_size,
    pg_size_pretty(pg_total_relation_size('properties')) as properties_size,
    (SELECT COUNT(*) FROM properties) as total_properties;
"
```

### Monitor Docker Containers

```bash
# Resource usage
docker stats

# Container health
docker compose ps

# Restart if needed
docker compose restart postgres_worker
```

### Setup Log Rotation

```bash
nano /etc/logrotate.d/movepaser
```

**Content**:
```
/var/log/movepaser/*.log {
    daily
    rotate 7
    compress
    delaycompress
    missingok
    notifempty
    create 0640 moveparser moveparser
}
```

---

## Step 10: Backup Strategy

### Automated Backups

Already configured in Step 8 (runs daily at 3 AM).

### Manual Backup

```bash
# Create immediate backup
/opt/movepaser/scripts/backup_database.sh

# List backups
ls -lh /opt/movepaser/backups/

# Backup size
du -sh /opt/movepaser/backups/
```

### Restore from Backup

```bash
# Stop application
docker compose down

# Restore specific backup
cd /opt/movepaser
gunzip -c backups/rightmove_20260307_030000.sql.gz | \
  docker compose exec -T postgres psql -U postgres rightmove

# Restart application
docker compose up -d
```

---

## Step 11: Security Hardening

### Setup SSH Key Authentication

**On your local machine**:
```bash
# Generate SSH key
ssh-keygen -t ed25519 -C "your_email@example.com"

# Copy to VPS
ssh-copy-id root@YOUR_VPS_IP
```

**On VPS, disable password authentication**:
```bash
nano /etc/ssh/sshd_config
```

Change these lines:
```
PasswordAuthentication no
PermitRootLogin prohibit-password
```

Restart SSH:
```bash
systemctl restart sshd
```

### Fail2Ban

```bash
# Install fail2ban
apt install fail2ban -y

# Configure
nano /etc/fail2ban/jail.local
```

**Content**:
```ini
[sshd]
enabled = true
port = 22
filter = sshd
logpath = /var/log/auth.log
maxretry = 3
bantime = 3600
```

**Start fail2ban**:
```bash
systemctl enable fail2ban
systemctl start fail2ban

# Check status
fail2ban-client status sshd
```

### Automatic Security Updates

```bash
# Enable automatic updates
apt install unattended-upgrades -y
dpkg-reconfigure -plow unattended-upgrades
# Select "Yes"
```

---

## Part 2: Email Configuration

## Step 12: IONOS Email Setup

### Create IONOS Email Address

1. Login to IONOS Control Panel: https://www.ionos.co.uk/
2. Go to **Email & Office**
3. Create email: `noreply@yourdomain.com`
4. Set a strong password

### Get SMTP Credentials

**IONOS SMTP Server Details**:
```
SMTP Server: smtp.ionos.co.uk
Port: 587 (TLS/STARTTLS)
Security: STARTTLS
Authentication: Required
Username: noreply@yourdomain.com (full email)
Password: Your email password
```

**To reset password**:
1. IONOS Control Panel → Email & Office
2. Find your email → ... (three dots) → Change password

---

## Step 13: Configure SMTP

### Install SMTP Library

```bash
# Already in requirements.txt
aiosmtplib==3.0.1
```

### SMTP Module

The project includes `workers/email_smtp.py` for IONOS SMTP sending.

### Update Environment Variables

Add to `.env`:

```bash
# IONOS SMTP Configuration
SMTP_HOST=smtp.ionos.co.uk
SMTP_PORT=587
SMTP_USER=noreply@yourdomain.com
SMTP_PASSWORD=your_ionos_email_password
SMTP_FROM_EMAIL=noreply@yourdomain.com
SMTP_FROM_NAME=Rightmove Property Alerts
```

### Update docker-compose.yml

Add to `postgres_worker` environment:

```yaml
services:
  postgres_worker:
    environment:
      - SMTP_HOST=${SMTP_HOST}
      - SMTP_PORT=${SMTP_PORT}
      - SMTP_USER=${SMTP_USER}
      - SMTP_PASSWORD=${SMTP_PASSWORD}
      - SMTP_FROM_EMAIL=${SMTP_FROM_EMAIL}
      - SMTP_FROM_NAME=${SMTP_FROM_NAME}
```

---

## Step 14: DNS Configuration

### SPF Record

Add SPF record to your domain DNS:

```
Type: TXT
Name: @
Value: v=spf1 include:_spf.ionos.co.uk ~all
```

### DMARC Record

Add DMARC record:

```
Type: TXT
Name: _dmarc
Value: v=DMARC1; p=none; rua=mailto:noreply@yourdomain.com; sp=none; adkim=r; aspf=r
```

**Note**: IONOS automatically configures DKIM - no manual setup needed.

### Verify DNS Propagation

```bash
# Check SPF
nslookup -type=TXT yourdomain.com

# Check DMARC
nslookup -type=TXT _dmarc.yourdomain.com
```

DNS propagation takes 15-30 minutes, up to 24-48 hours maximum.

---

## Step 15: Test Email Sending

### Test Script

The project includes `test_ionos_email.py`:

```bash
# Set environment variables
export SMTP_HOST=smtp.ionos.co.uk
export SMTP_PORT=587
export SMTP_USER=noreply@yourdomain.com
export SMTP_PASSWORD=your_password

# Run test
python test_ionos_email.py
# Enter recipient email when prompted
```

### Rebuild and Deploy

```bash
# Rebuild containers
docker compose down
docker compose build
docker compose up -d

# Check logs
docker compose logs -f postgres_worker
```

### Email Deliverability Testing

Test with mail-tester.com:
1. Send test email to the address shown on https://www.mail-tester.com
2. Check your score (should be 9/10 or 10/10)
3. If lower, review DNS configuration

### IONOS Email Limits

- **Sending limit**: 500 emails/day
- **Attachment size**: 50 MB per email

---

## Part 3: GitHub CI/CD

## Step 16: GitHub Repository Setup

### Create Repository

1. Go to https://github.com/new
2. Repository name: `movepaser`
3. Privacy: Private (recommended)
4. Click "Create repository"

### Initialize Git

```bash
# On local machine
cd C:\Users\Rostyslav\PycharmProjects\movePaser

git init
git add .
git commit -m "Initial commit"
git branch -M main
git remote add origin https://github.com/yourusername/movepaser.git
git push -u origin main
```

---

## Step 17: GitHub Secrets Configuration

Go to GitHub repository → Settings → Secrets and variables → Actions

Add these secrets:

| Secret Name | Value | Description |
|-------------|-------|-------------|
| `VPS_HOST` | `YOUR_VPS_IP` | VPS IP address |
| `VPS_USER` | `root` | SSH username |
| `VPS_SSH_KEY` | `[private key content]` | SSH private key |
| `DB_PASSWORD` | `your_db_password` | PostgreSQL password |
| `MINIO_ROOT_PASSWORD` | `your_minio_password` | MinIO password |
| `SMTP_USER` | `noreply@yourdomain.com` | IONOS email |
| `SMTP_PASSWORD` | `your_email_password` | IONOS email password |

### Generate SSH Key for GitHub Actions

**On your local machine**:
```bash
# Generate SSH key
ssh-keygen -t ed25519 -f ~/.ssh/github_actions_deploy -C "github-actions"

# Copy public key to VPS
ssh-copy-id -i ~/.ssh/github_actions_deploy.pub root@YOUR_VPS_IP

# Copy private key content for GitHub Secret
cat ~/.ssh/github_actions_deploy
# Copy the entire output including BEGIN/END lines
```

---

## Step 18: CI/CD Workflows

### CI Workflow (Testing)

Already included in `.github/workflows/ci.yml` - runs tests on every push/PR.

### CD Workflow (Production Deployment)

Already included in `.github/workflows/deploy-production.yml` - auto-deploys on push to `main`.

### Key Features

**Automated workflow**:
1. Push code to `main` branch
2. GitHub Actions triggers
3. Creates database backup on VPS
4. Transfers code via rsync
5. Rebuilds Docker containers
6. Restarts services
7. Sends notification on success/failure

---

## Step 19: Automated Deployment

### Deploy Your Changes

```bash
# Make changes locally
git add .
git commit -m "feat: add new feature"
git push origin main
```

GitHub Actions will automatically:
- ✅ Run tests
- ✅ Create backup
- ✅ Deploy to VPS
- ✅ Restart services

### Monitor Deployment

Watch deployment progress:
1. Go to GitHub repository → Actions tab
2. Click on the latest workflow run
3. View logs in real-time

### Check Deployment on VPS

```bash
# SSH to VPS
ssh root@YOUR_VPS_IP

# Check containers
cd /opt/movepaser
docker compose ps

# View logs
docker compose logs -f postgres_worker
```

---

## Cost Breakdown

### Monthly Costs

| Service | Cost | Notes |
|---------|------|-------|
| IONOS VPS Linux L | £16/month | 8GB RAM, 4 vCPU |
| IONOS Backup (optional) | £2/month | Automatic snapshots |
| IONOS Email | £0 | Included with domain |
| Domain (optional) | £10/year | ~£1/month |
| **Total** | **£17-19/month** | **~£204-228/year** |

### Cost Optimization

**Budget option** (£8/month):
- VPS M (4GB RAM)
- Skip backup service
- Manual backups

**Production recommended** (£18/month):
- VPS L (8GB RAM)
- Backup enabled
- Professional setup

---

## Troubleshooting

### Container Won't Start

```bash
# Check logs
docker compose logs postgres_worker

# Remove old containers
docker compose down
docker compose up -d
```

### Database Connection Errors

```bash
# Check PostgreSQL
docker compose ps postgres

# Check logs
docker compose logs postgres

# Test connection
docker compose exec postgres psql -U postgres -d rightmove
```

### Email Not Sending

```bash
# Check SMTP credentials
echo $SMTP_USER
echo $SMTP_PASSWORD

# Test SMTP connection
python test_ionos_email.py

# Check logs
tail -100 /var/log/movepaser/email.log
```

### Out of Memory

```bash
# Check memory
free -h

# Check Docker memory
docker stats

# Upgrade to VPS XL if needed
```

### Disk Full

```bash
# Check disk usage
df -h

# Clean up Docker
docker system prune -a

# Clean up logs
find /var/log -name "*.log" -mtime +30 -delete

# Clean up backups
find /opt/movepaser/backups -mtime +7 -delete
```

---

## Quick Reference Commands

```bash
# SSH to server
ssh root@YOUR_VPS_IP

# Check all containers
docker compose ps

# View logs
docker compose logs -f

# Restart everything
docker compose restart

# Rebuild and restart
docker compose up -d --build

# Check database
docker compose exec postgres psql -U postgres -d rightmove

# Manual scraper run
docker compose exec postgres_worker python -m scraper.run_v2_pom

# Check backups
ls -lh /opt/movepaser/backups/

# Monitor resources
docker stats
htop
```

---

## Conclusion

Your Rightmove property scraper is now fully deployed on IONOS VPS with:

- ✅ Automated daily scraping
- ✅ IONOS email notifications (500/day limit)
- ✅ GitHub CI/CD pipeline
- ✅ Automatic database backups
- ✅ Monitoring and logging
- ✅ Security hardening

**Total monthly cost**: £17-19

**Email deliverability**: 9-10/10 with proper DNS configuration

Good luck with your property scraping! 🏠
