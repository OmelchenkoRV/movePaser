# Running Migrations on Production

## Automated (CI/CD)

Migrations run automatically during deployment via GitHub Actions:
1. Code is pushed to `main` branch
2. CI tests pass
3. Deployment workflow builds Docker images
4. Migrations run inside Docker container
5. Containers restart with new code

## Manual Migration (SSH)

If you need to run migrations manually on the production server:

### Using Docker (Recommended)

```bash
# SSH into server
ssh user@your-server

# Navigate to project
cd /opt/movepaser

# Run migrations using Docker
docker compose \
  --env-file .env.prod \
  -f docker-compose.yml \
  -f docker-compose.prod.yml \
  run --rm \
  --no-deps \
  postgres_worker \
  alembic upgrade head
```

### Check Current Migration Status

```bash
# Check which migration is currently applied
docker compose \
  --env-file .env.prod \
  -f docker-compose.yml \
  -f docker-compose.prod.yml \
  run --rm \
  --no-deps \
  postgres_worker \
  alembic current

# View migration history
docker compose \
  --env-file .env.prod \
  -f docker-compose.yml \
  -f docker-compose.prod.yml \
  run --rm \
  --no-deps \
  postgres_worker \
  alembic history --verbose
```

### Rollback Migration

```bash
# Rollback one migration
docker compose \
  --env-file .env.prod \
  -f docker-compose.yml \
  -f docker-compose.prod.yml \
  run --rm \
  --no-deps \
  postgres_worker \
  alembic downgrade -1

# Rollback to specific revision
docker compose \
  --env-file .env.prod \
  -f docker-compose.yml \
  -f docker-compose.prod.yml \
  run --rm \
  --no-deps \
  postgres_worker \
  alembic downgrade 001
```

## Troubleshooting

### Migration Fails During Deployment

If the deployment fails at the migration step:

1. Check the GitHub Actions logs for the error
2. SSH into the server to investigate
3. Check migration status:
   ```bash
   docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml run --rm --no-deps postgres_worker alembic current
   ```
4. Check database directly:
   ```bash
   psql -d rightmove_scraper -c "SELECT * FROM alembic_version;"
   ```

### Database Connection Issues

If migrations can't connect to the database:

1. Verify `.env.prod` has correct database credentials
2. Check PostgreSQL is running:
   ```bash
   pg_isready -h localhost -U postgres
   ```
3. Test connection manually:
   ```bash
   psql -h localhost -U postgres -d rightmove_scraper -c "SELECT 1;"
   ```

### Migration Already Applied

If you see "Already at head":
- Migration has already run successfully
- This is normal - Alembic tracks which migrations are applied
- No action needed

### Constraint Violations

If migration 001 fails with constraint violations:
- Some places have NULL parent_id when they shouldn't
- The migration includes data cleanup steps
- Check the error message for which place types have issues
- See `alembic/versions/001_add_parent_id_constraint.py` for details

## Emergency: Skip Migration

If you need to deploy without running migrations (emergency only):

Temporarily comment out the migration step in `.github/workflows/deploy-production.yml`, then:

```bash
# Deploy
git push origin main

# Later, run migration manually
ssh user@your-server
cd /opt/movepaser
docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml run --rm --no-deps postgres_worker alembic upgrade head
```

**Warning**: Only do this if migrations are blocking a critical hotfix. Always run migrations as soon as possible after.

## Best Practices

1. **Always test migrations locally first**
   ```bash
   alembic upgrade head
   ```

2. **Backup before manual migrations**
   ```bash
   ssh user@your-server
   cd /opt/movepaser
   ./scripts/backup_database.sh  # if exists
   ```

3. **Monitor after deployment**
   - Check GitHub Actions logs
   - Verify services are healthy
   - Check application logs for errors

4. **Never edit applied migrations**
   - Once a migration is in production, never modify it
   - Create a new migration to fix issues instead

## See Also

- Main migrations README: `alembic/README.md`
- Migration file: `alembic/versions/001_add_parent_id_constraint.py`
- CI/CD workflow: `.github/workflows/deploy-production.yml`
