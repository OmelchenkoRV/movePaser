# Database Migrations with Alembic

This directory contains database migrations for the Rightmove Property Scraper project using Alembic.

## Overview

Alembic is a database migration tool for SQLAlchemy. It allows you to:
- Version control your database schema
- Apply incremental changes to production databases safely
- Rollback changes if needed
- Track migration history

## Prerequisites

Install dependencies:
```bash
pip install -r requirements.txt
```

This includes `alembic==1.13.1` and `asyncpg==0.29.0`.

## Configuration

The migration system uses your existing database configuration from `db/config.py`, which reads from your `.env` file:

```bash
DB_HOST=localhost
DB_PORT=5432
DB_NAME=rightmove_scraper
DB_USER=postgres
DB_PASSWORD=your_password
```

## Migration Files

Migrations are stored in `alembic/versions/`:

- `001_add_parent_id_constraint.py` - Adds check constraint to ensure only counties can have NULL parent_id

## Common Commands

### Apply All Pending Migrations (Upgrade)

```bash
alembic upgrade head
```

This runs all migrations that haven't been applied yet.

### Apply Specific Migration

```bash
# Upgrade to a specific revision
alembic upgrade 001

# Or use relative migrations
alembic upgrade +1  # Apply next migration
```

### Rollback Migrations (Downgrade)

```bash
# Rollback to previous migration
alembic downgrade -1

# Rollback to specific revision
alembic downgrade 001

# Rollback all migrations
alembic downgrade base
```

### Check Current Migration Status

```bash
alembic current
```

Shows which migration is currently applied.

### View Migration History

```bash
alembic history --verbose
```

Shows all available migrations and their status.

### Create New Migration

```bash
alembic revision -m "description of changes"
```

This creates a new migration file in `alembic/versions/`.

## Migration Workflow

### 1. Development Environment

When developing new database changes:

```bash
# Create a new migration
alembic revision -m "add new column to properties"

# Edit the generated file in alembic/versions/
# Add your upgrade() and downgrade() logic

# Test the migration
alembic upgrade head

# Test the rollback
alembic downgrade -1

# If everything works, commit the migration file
git add alembic/versions/xxx_add_new_column_to_properties.py
git commit -m "Add migration for new property column"
```

### 2. Production Deployment

When deploying to production:

```bash
# SSH into production server
ssh user@your-server

# Navigate to project directory
cd /path/to/movePaser

# Pull latest code (includes new migrations)
git pull

# Apply migrations
alembic upgrade head

# Restart application if needed
docker-compose restart
```

## Current Migrations

### 001: Add parent_id Constraint (2026-04-08)

**Purpose:** Prevent data integrity issues in the hierarchical places table.

**What it does:**
- Adds a check constraint to ensure only counties can have NULL parent_id
- Towns, localities, and postcodes must have a parent_id

**Why:** During geocoding, duplicate towns were sometimes created with NULL parent_id, causing hierarchy inconsistencies.

**Upgrade:**
```sql
ALTER TABLE places ADD CONSTRAINT check_town_has_parent
CHECK (
  place_type = 'county' OR
  (place_type != 'county' AND parent_id IS NOT NULL)
);
```

**Downgrade:**
```sql
ALTER TABLE places DROP CONSTRAINT check_town_has_parent;
```

## Troubleshooting

### Migration Fails to Apply

If a migration fails:

1. Check the error message carefully
2. The migration is transactional - if it fails, nothing is applied
3. Fix the issue (data or migration code)
4. Run `alembic upgrade head` again

### Check Constraint Violation

If migration 001 fails with:
```
ERROR: check constraint "check_town_has_parent" is violated by some row
```

This means you have orphaned places (non-counties with NULL parent_id). Fix them first:

```sql
-- Find orphaned places
SELECT place_type, COUNT(*)
FROM places
WHERE parent_id IS NULL AND place_type != 'county'
GROUP BY place_type;

-- Fix them before applying migration
-- See docs/DATABASE_REFACTORING_PROPOSAL.md for details
```

### Database Connection Issues

If Alembic can't connect:

1. Verify your `.env` file has correct credentials
2. Test connection manually:
   ```python
   from db.config import DB_CONFIG
   print(DB_CONFIG)
   ```
3. Ensure PostgreSQL is running
4. Check network/firewall settings

### Wrong Migration Applied

If you accidentally applied the wrong migration:

```bash
# Rollback to previous state
alembic downgrade -1

# Or rollback to specific revision
alembic downgrade <revision_id>
```

## Best Practices

1. **Always test migrations locally first** before applying to production
2. **Always write downgrade() logic** so you can rollback if needed
3. **Backup production database** before running migrations
4. **Make migrations idempotent** where possible (safe to run multiple times)
5. **Keep migrations small** and focused on one change
6. **Document complex migrations** with clear comments

## CI/CD Integration

Migrations can be automated in your deployment pipeline:

```yaml
# .github/workflows/deploy-production.yml
- name: Run database migrations
  run: |
    alembic upgrade head
```

This ensures migrations are always applied during deployment.

## Additional Resources

- [Alembic Documentation](https://alembic.sqlalchemy.org/)
- [Alembic Tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html)
- Project Database Schema: `db/database.py`
- Database Refactoring Docs: `docs/DATABASE_REFACTORING_PROPOSAL.md`

## Support

For questions or issues with migrations:
1. Check this README
2. Review the migration file comments
3. Consult the project documentation in `docs/`
4. Contact the development team
